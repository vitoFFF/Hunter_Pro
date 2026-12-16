#!/usr/bin/env python3
"""Safely patches index.html for WildTrack invite verification & Boss invite list,
and generates supabase_invite_fix.sql in the project directory."""

from pathlib import Path
import shutil
import sys
import tempfile
from datetime import datetime

MARKER = "verifyInviteToken"

SQL_CONTENT = """-- WildTrack: Pre-signup invite validation + max_uses (default 1) + Boss invite list
-- Run this script once in Supabase Dashboard -> SQL Editor

-- 1. Add max_uses (default 1 = single-use) and use_count columns
ALTER TABLE public.invites
  ADD COLUMN IF NOT EXISTS max_uses integer NOT NULL DEFAULT 1,
  ADD COLUMN IF NOT EXISTS use_count integer NOT NULL DEFAULT 0;

DO $$
BEGIN
  ALTER TABLE public.invites
    ADD CONSTRAINT invites_max_uses_positive CHECK (max_uses >= 1);
EXCEPTION
  WHEN duplicate_object THEN NULL;
END $$;

-- Backfill already-used rows so existing 1-time tokens stay marked as used
UPDATE public.invites
SET use_count = 1
WHERE used_by IS NOT NULL
  AND use_count = 0;

-- 2. Public RPC called on page load (?invite=...) to validate token BEFORE signup
CREATE OR REPLACE FUNCTION public.check_invite_token(p_token text)
RETURNS jsonb
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
  inv public.invites%rowtype;
  v_used int;
  v_max int;
BEGIN
  IF p_token IS NULL OR btrim(p_token) = '' THEN
    RETURN jsonb_build_object('status', 'invalid');
  END IF;

  SELECT * INTO inv
  FROM public.invites
  WHERE token = btrim(p_token)
  LIMIT 1;

  IF NOT FOUND THEN
    RETURN jsonb_build_object('status', 'invalid');
  END IF;

  v_max := GREATEST(1, COALESCE(inv.max_uses, 1));
  v_used := GREATEST(
    COALESCE(inv.use_count, 0),
    CASE WHEN inv.used_by IS NOT NULL THEN 1 ELSE 0 END
  );

  IF v_used >= v_max THEN
    RETURN jsonb_build_object(
      'status', 'used',
      'use_count', v_used,
      'max_uses', v_max,
      'remaining_uses', 0,
      'expires_at', inv.expires_at
    );
  END IF;

  IF inv.expires_at <= now() THEN
    RETURN jsonb_build_object(
      'status', 'expired',
      'use_count', v_used,
      'max_uses', v_max,
      'remaining_uses', GREATEST(0, v_max - v_used),
      'expires_at', inv.expires_at
    );
  END IF;

  RETURN jsonb_build_object(
    'status', 'valid',
    'use_count', v_used,
    'max_uses', v_max,
    'remaining_uses', GREATEST(0, v_max - v_used),
    'expires_at', inv.expires_at
  );
END;
$$;

REVOKE ALL ON FUNCTION public.check_invite_token(text) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.check_invite_token(text) TO anon, authenticated;

-- 3. Update handle_new_user() trigger to enforce max_uses / use_count safely
CREATE OR REPLACE FUNCTION public.handle_new_user()
RETURNS trigger
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
DECLARE
  boss_count int;
  invite_tok text;
  inv public.invites%rowtype;
  assigned_role text := 'member';
  v_used int;
  v_max int;
BEGIN
  SELECT count(*) INTO boss_count FROM public.profiles WHERE role = 'boss';

  invite_tok := NULLIF(btrim(new.raw_user_meta_data->>'invite_token'), '');

  IF boss_count = 0 THEN
    assigned_role := 'boss';
  ELSE
    IF invite_tok IS NULL THEN
      RAISE EXCEPTION 'Invite required. Ask the Boss for an invite link.';
    END IF;

    SELECT * INTO inv
    FROM public.invites
    WHERE token = invite_tok
      AND expires_at > now()
    FOR UPDATE;

    IF NOT FOUND THEN
      RAISE EXCEPTION 'Invalid or expired invite token.';
    END IF;

    v_max := GREATEST(1, COALESCE(inv.max_uses, 1));
    v_used := GREATEST(
      COALESCE(inv.use_count, 0),
      CASE WHEN inv.used_by IS NOT NULL THEN 1 ELSE 0 END
    );

    IF v_used >= v_max THEN
      RAISE EXCEPTION 'Invalid or expired invite token.';
    END IF;

    assigned_role := 'member';
  END IF;

  INSERT INTO public.profiles (id, email, display_name, role)
  VALUES (
    new.id,
    new.email,
    coalesce(new.raw_user_meta_data->>'display_name', split_part(new.email, '@', 1), 'Hunter'),
    assigned_role
  );

  IF assigned_role = 'member' AND invite_tok IS NOT NULL THEN
    UPDATE public.invites
    SET
      use_count = GREATEST(COALESCE(use_count, 0), CASE WHEN used_by IS NOT NULL THEN 1 ELSE 0 END) + 1,
      used_by = COALESCE(used_by, new.id),
      used_at = now()
    WHERE id = inv.id;
  END IF;

  RETURN new;
END;
$$;

-- 4. Boss-only RPCs to list and delete invites with live status
CREATE OR REPLACE FUNCTION public.list_team_invites()
RETURNS TABLE (
  id uuid,
  token text,
  created_at timestamptz,
  expires_at timestamptz,
  used_at timestamptz,
  used_by uuid,
  use_count int,
  max_uses int,
  used_by_name text,
  used_by_email text
)
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM public.profiles p
    WHERE p.id = auth.uid() AND p.role = 'boss'
  ) THEN
    RAISE EXCEPTION 'Only boss can view invites.';
  END IF;

  RETURN QUERY
  SELECT
    i.id,
    i.token,
    i.created_at,
    i.expires_at,
    i.used_at,
    i.used_by,
    GREATEST(
      COALESCE(i.use_count, 0),
      CASE WHEN i.used_by IS NOT NULL THEN 1 ELSE 0 END
    )::int AS use_count,
    GREATEST(1, COALESCE(i.max_uses, 1))::int AS max_uses,
    pr.display_name AS used_by_name,
    pr.email AS used_by_email
  FROM public.invites i
  LEFT JOIN public.profiles pr ON pr.id = i.used_by
  ORDER BY i.created_at DESC
  LIMIT 30;
END;
$$;

REVOKE ALL ON FUNCTION public.list_team_invites() FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.list_team_invites() TO authenticated;

CREATE OR REPLACE FUNCTION public.delete_team_invite(p_id uuid)
RETURNS void
LANGUAGE plpgsql
SECURITY DEFINER
SET search_path = public
AS $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM public.profiles p
    WHERE p.id = auth.uid() AND p.role = 'boss'
  ) THEN
    RAISE EXCEPTION 'Only boss can delete invites.';
  END IF;

  DELETE FROM public.invites WHERE id = p_id;
END;
$$;

REVOKE ALL ON FUNCTION public.delete_team_invite(uuid) FROM PUBLIC;
GRANT EXECUTE ON FUNCTION public.delete_team_invite(uuid) TO authenticated;
"""

PATCHES = [
    (
        "CSS invite banner & list styles",
        """    .invite-banner {
      background: rgba(245, 158, 11, 0.12);
      border: 1px solid rgba(245, 158, 11, 0.4);
      color: #fde68a;
      border-radius: 12px;
      padding: 10px 12px;
      font-size: 12px; font-weight: 700;
      margin-bottom: 14px;
      display: none;
    }
    .invite-banner.show { display: block; }""",
        """    .invite-banner {
      background: rgba(245, 158, 11, 0.12);
      border: 1px solid rgba(245, 158, 11, 0.4);
      color: #fde68a;
      border-radius: 12px;
      padding: 10px 12px;
      font-size: 12px; font-weight: 700;
      margin-bottom: 14px;
      display: none;
    }
    .invite-banner.show { display: block; }
    .invite-banner.valid {
      background: rgba(16, 185, 129, 0.14);
      border-color: rgba(16, 185, 129, 0.45);
      color: #6ee7b7;
    }
    .invite-banner.invalid {
      background: rgba(239, 68, 68, 0.14);
      border-color: rgba(239, 68, 68, 0.45);
      color: #fca5a5;
    }
    [data-theme="light"] .invite-banner { color: #92400e; }
    [data-theme="light"] .invite-banner.valid { color: #065f46; }
    [data-theme="light"] .invite-banner.invalid { color: #991b1b; }
    .invite-item {
      display: flex; align-items: center; gap: 8px;
      padding: 8px 10px; border-radius: 12px;
      background: var(--row-bg); border: 1px solid var(--row-border);
      font-size: 11px;
    }
    .invite-status-pill {
      display: inline-flex; align-items: center; gap: 4px;
      font-size: 10px; font-weight: 800;
      padding: 2px 7px; border-radius: 999px;
      white-space: nowrap;
    }
    .invite-status-pill.free {
      background: rgba(16, 185, 129, 0.16); color: #34d399;
      border: 1px solid rgba(16, 185, 129, 0.35);
    }
    .invite-status-pill.used {
      background: rgba(148, 163, 184, 0.14); color: var(--muted);
      border: 1px solid rgba(148, 163, 184, 0.28);
    }
    .invite-status-pill.expired {
      background: rgba(239, 68, 68, 0.14); color: #f87171;
      border: 1px solid rgba(239, 68, 68, 0.32);
    }""",
    ),
    (
        "Auth gate clear-invite helper button",
        """      <form id="authLoginForm" class="space-y-3" onsubmit="event.preventDefault(); authSubmit();">
        <div>
          <label class="text-slate-400 font-bold text-xs block mb-1">Email</label>
          <input id="loginEmail" type="email" class="input" autocomplete="email" placeholder="you@email.com" required>
        </div>
        <div>
          <label class="text-slate-400 font-bold text-xs block mb-1">Password</label>
          <input id="loginPassword" type="password" class="input" autocomplete="current-password" placeholder="••••••••" required>
        </div>
        <button type="submit" class="btn green w-full !min-h-[48px]" id="authSubmitBtn">
          Sign in
        </button>
      </form>""",
        """      <form id="authLoginForm" class="space-y-3" onsubmit="event.preventDefault(); authSubmit();">
        <div>
          <label class="text-slate-400 font-bold text-xs block mb-1">Email</label>
          <input id="loginEmail" type="email" class="input" autocomplete="email" placeholder="you@email.com" required>
        </div>
        <div>
          <label class="text-slate-400 font-bold text-xs block mb-1">Password</label>
          <input id="loginPassword" type="password" class="input" autocomplete="current-password" placeholder="••••••••" required>
        </div>
        <button type="submit" class="btn green w-full !min-h-[48px]" id="authSubmitBtn">
          Sign in
        </button>
      </form>
      <button type="button" id="inviteClearBtn" class="btn dark w-full !min-h-[40px] text-xs mt-3 hidden" onclick="clearPendingInvite()">
        ← შესვლა არსებული ანგარიშით
      </button>""",
    ),
    (
        "Boss invite panel with max_uses and status list",
        """        <!-- Boss-only: Invite -->
        <div id="bossInvitePanel" class="card mb-3 hidden">
          <div class="flex items-center gap-2 mb-2">
            <i data-lucide="link" class="w-4 h-4 text-amber-400"></i>
            <b class="text-sm">Invite team member</b>
          </div>
          <p class="text-[11px] text-slate-400 mb-3 leading-relaxed">
            Create a link and send it via WhatsApp, Messenger, SMS, etc. The person opens the link, enters email + password, and joins as a member.
          </p>
          <button class="btn amber w-full !min-h-[40px] text-xs mb-2" onclick="createInviteLink()">
            <i data-lucide="user-plus" class="w-3.5 h-3.5"></i>
            Create invite link
          </button>
          <div id="inviteLinkBox" class="hidden">
            <input id="inviteLinkInput" class="input text-[11px] font-mono mb-2" readonly>
            <div class="grid grid-cols-3 gap-2">
              <button class="btn dark !min-h-[36px] text-xs" onclick="copyInviteLink()">
                <i data-lucide="copy" class="w-3.5 h-3.5"></i> Copy
              </button>
              <button class="btn dark !min-h-[36px] text-xs" onclick="shareInviteWhatsApp()">
                WhatsApp
              </button>
              <button class="btn dark !min-h-[36px] text-xs" onclick="shareInviteNative()">
                Share
              </button>
            </div>
          </div>
        </div>""",
        """        <!-- Boss-only: Invite -->
        <div id="bossInvitePanel" class="card mb-3 hidden">
          <div class="flex items-center gap-2 mb-2">
            <i data-lucide="link" class="w-4 h-4 text-amber-400"></i>
            <b class="text-sm">წევრის მოწვევა</b>
          </div>
          <p class="text-[11px] text-slate-400 mb-3 leading-relaxed">
            ნაგულისხმევად 1 ბმული არის ერთჯერადი (1 წევრისთვის) და მოქმედებს 7 დღე. სურვილის შემთხვევაში შეგიძლიათ გაზარდოთ გამოყენების ლიმიტი (max_uses).
          </p>
          <div class="flex items-center gap-2 mb-2">
            <div class="shrink-0" style="width:92px;">
              <label for="inviteMaxUses" class="text-[9px] text-slate-400 font-bold block mb-0.5">ლიმიტი (კაცი)</label>
              <input id="inviteMaxUses" type="number" min="1" max="100" value="1" class="input !py-2 !min-h-[40px] text-xs text-center font-bold">
            </div>
            <button class="btn amber grow !min-h-[40px] text-xs self-end" onclick="createInviteLink()">
              <i data-lucide="user-plus" class="w-3.5 h-3.5"></i>
              ბმულის შექმნა
            </button>
          </div>
          <div id="inviteLinkBox" class="hidden">
            <input id="inviteLinkInput" class="input text-[11px] font-mono mb-2" readonly>
            <div class="grid grid-cols-3 gap-2">
              <button class="btn dark !min-h-[36px] text-xs" onclick="copyInviteLink()">
                <i data-lucide="copy" class="w-3.5 h-3.5"></i> კოპირება
              </button>
              <button class="btn dark !min-h-[36px] text-xs" onclick="shareInviteWhatsApp()">
                WhatsApp
              </button>
              <button class="btn dark !min-h-[36px] text-xs" onclick="shareInviteNative()">
                გაზიარება
              </button>
            </div>
          </div>
          <div id="bossInvitesWrap" class="mt-3 pt-3 border-t border-[var(--card-border)]">
            <div class="flex items-center justify-between mb-2">
              <span class="text-[11px] font-extrabold text-slate-400">შექმნილი ბმულები</span>
              <button type="button" class="btn dark !min-h-[28px] !px-2 text-[10px]" onclick="loadBossInvites(true)" title="განახლება">
                <i data-lucide="refresh-cw" class="w-3 h-3"></i>
              </button>
            </div>
            <div id="bossInvitesList" class="flex flex-col gap-1.5"></div>
          </div>
        </div>""",
    ),
    (
        "Pre-signup invite token verification & Georgian error handling",
        """    function parseInviteFromUrl() {
      try {
        const params = new URLSearchParams(location.search);
        const tok = params.get('invite');
        if (tok) {
          pendingInviteToken = tok;
          const banner = document.getElementById('inviteBanner');
          if (banner) banner.classList.add('show');
          const btn = document.getElementById('authSubmitBtn');
          if (btn) btn.textContent = 'Join team';
        }
      } catch (e) {}
    }

    async function authSubmit() {
      if (!isConfigured()) {
        showAuthError('Configure Supabase keys in the app first.');
        return;
      }
      const email = document.getElementById('loginEmail').value.trim();
      const password = document.getElementById('loginPassword').value;
      if (!email || !password) {
        showAuthError('Email and password required');
        return;
      }
      if (password.length < 6) {
        showAuthError('Password must be at least 6 characters');
        return;
      }
      showAuthError('');
      const btn = document.getElementById('authSubmitBtn');
      if (btn) { btn.disabled = true; btn.style.opacity = '0.7'; }

      try {
        // Invite link → create member account, then session
        if (pendingInviteToken) {
          const { data, error } = await sb.auth.signUp({
            email,
            password,
            options: {
              data: {
                display_name: email.split('@')[0],
                invite_token: pendingInviteToken
              }
            }
          });
          if (error) {
            showAuthError(error.message);
            return;
          }
          if (data.session) {
            await onAuthSuccess(data.session);
          } else {
            // Email confirm required — try immediate sign-in
            const { data: d2, error: e2 } = await sb.auth.signInWithPassword({ email, password });
            if (e2 || !d2.session) {
              showAuthError('Account created. Confirm email in Supabase, then Sign in.');
              return;
            }
            await onAuthSuccess(d2.session);
          }
          return;
        }

        // Normal: sign in existing user (admin created in Supabase)
        const { data, error } = await sb.auth.signInWithPassword({ email, password });
        if (error) {
          showAuthError(error.message || 'Wrong email or password');
          return;
        }
        if (!data.session) {
          showAuthError('No session. Disable email confirm in Supabase Auth settings.');
          return;
        }
        await onAuthSuccess(data.session);
      } catch (e) {
        showAuthError(e.message || 'Sign in failed');
      } finally {
        if (btn) { btn.disabled = false; btn.style.opacity = '1'; }
      }
    }""",
        """    let pendingInviteInfo = null;

    function setInviteUiState(status, info = null) {
      const banner = document.getElementById('inviteBanner');
      const btn = document.getElementById('authSubmitBtn');
      const emailEl = document.getElementById('loginEmail');
      const passEl = document.getElementById('loginPassword');
      const clearBtn = document.getElementById('inviteClearBtn');

      if (clearBtn) clearBtn.classList.toggle('hidden', !pendingInviteToken);
      if (!banner) return;

      banner.classList.remove('valid', 'invalid');

      if (!pendingInviteToken) {
        banner.classList.remove('show');
        showAuthError('');
        if (emailEl) emailEl.disabled = false;
        if (passEl) passEl.disabled = false;
        if (btn) {
          btn.disabled = false;
          btn.style.opacity = '1';
          btn.textContent = 'Sign in';
        }
        return;
      }

      banner.classList.add('show');

      if (status === 'checking') {
        banner.textContent = '⏳ მოსაწვევი ბმული მოწმდება...';
        showAuthError('');
        if (btn) {
          btn.disabled = true;
          btn.style.opacity = '0.7';
          btn.textContent = 'შემოწმება...';
        }
        return;
      }

      if (status === 'valid') {
        banner.classList.add('valid');
        const maxU = Number(info?.max_uses || 1);
        const remU = Number(info?.remaining_uses ?? maxU);
        banner.textContent = maxU > 1
          ? `🎫 ჯგუფში მოწვევა (თავისუფალია ${remU}/${maxU}) — შეიყვანეთ იმეილი და პაროლი`
          : '🎫 ჯგუფში მოწვევა — შეიყვანეთ იმეილი და მინ. 6-ნიშნა პაროლი';
        showAuthError('');
        if (emailEl) emailEl.disabled = false;
        if (passEl) passEl.disabled = false;
        if (btn) {
          btn.disabled = false;
          btn.style.opacity = '1';
          btn.textContent = 'ჯგუფში გაწევრიანება';
        }
        return;
      }

      banner.classList.add('invalid');
      if (emailEl) emailEl.disabled = true;
      if (passEl) passEl.disabled = true;
      if (btn) {
        btn.disabled = true;
        btn.style.opacity = '0.45';
        btn.textContent = 'ბმული არ მოქმედებს';
      }

      if (status === 'used') {
        const u = Number(info?.use_count || 1);
        const m = Number(info?.max_uses || 1);
        banner.textContent = '⛔ ეს მოსაწვევი ბმული უკვე გამოყენებულია';
        showAuthError(`ეს მოსაწვევი ბმული უკვე გამოყენებულია (${u}/${m}). თითო ბმული მხოლოდ ლიმიტირებულ წევრზე მუშაობს — სთხოვეთ ადმინს (Boss) შექმნას ახალი ბმული.`);
      } else if (status === 'expired') {
        banner.textContent = '⏰ ამ მოსაწვევ ბმულს ვადა გაუვიდა';
        showAuthError('ამ მოსაწვევ ბმულს ვადა გაუვიდა. სთხოვეთ ადმინს (Boss) გამოგიგზავნოთ ახალი ბმული.');
      } else {
        banner.textContent = '❌ მოსაწვევი ბმული არასწორია';
        showAuthError('მოსაწვევი ბმული არასწორია, არასრულია ან წაშლილია. სთხოვეთ ადმინს (Boss) ახალი ბმული.');
      }
    }

    function clearPendingInvite() {
      pendingInviteToken = null;
      pendingInviteInfo = null;
      setInviteUiState(null);
      try { history.replaceState({}, '', location.pathname); } catch (_) {}
    }

    async function verifyInviteToken(tok) {
      if (!tok || !isConfigured()) return null;
      try {
        const { data, error } = await sb.rpc('check_invite_token', { p_token: tok });
        if (error || !data || !data.status) return null;
        if (pendingInviteToken !== tok) return null;
        pendingInviteInfo = data;
        setInviteUiState(data.status, data);
        return data;
      } catch (e) {
        return null;
      }
    }

    function parseInviteFromUrl() {
      try {
        const params = new URLSearchParams(location.search);
        const tok = (params.get('invite') || '').trim();
        if (tok) {
          pendingInviteToken = tok;
          pendingInviteInfo = null;
          setInviteUiState('checking');
          verifyInviteToken(tok).then((res) => {
            if (!res && pendingInviteToken === tok) {
              setInviteUiState('valid', { max_uses: 1, remaining_uses: 1 });
            }
          });
        }
      } catch (e) {}
    }

    async function authSubmit() {
      if (!isConfigured()) {
        showAuthError('Configure Supabase keys in the app first.');
        return;
      }
      const email = document.getElementById('loginEmail').value.trim();
      const password = document.getElementById('loginPassword').value;
      if (!email || !password) {
        showAuthError('შეიყვანეთ იმეილი და პაროლი');
        return;
      }
      if (password.length < 6) {
        showAuthError('პაროლი უნდა იყოს მინიმუმ 6 სიმბოლო');
        return;
      }
      showAuthError('');
      const btn = document.getElementById('authSubmitBtn');
      if (btn) { btn.disabled = true; btn.style.opacity = '0.7'; }
      let keepDisabled = false;

      try {
        // Invite link → verify token first, then create member account
        if (pendingInviteToken) {
          const check = await verifyInviteToken(pendingInviteToken);
          if (check && check.status !== 'valid') {
            keepDisabled = true;
            return;
          }
          const { data, error } = await sb.auth.signUp({
            email,
            password,
            options: {
              data: {
                display_name: email.split('@')[0],
                invite_token: pendingInviteToken
              }
            }
          });
          if (error) {
            const msg = error.message || '';
            if (/database error saving new user/i.test(msg)) {
              const recheck = await verifyInviteToken(pendingInviteToken);
              if (recheck && recheck.status !== 'valid') {
                keepDisabled = true;
                return;
              }
              showAuthError('მოსაწვევი ბმული უკვე გამოყენებულია ან ვადაგასულია. სთხოვეთ ადმინს (Boss) ახალი ბმული.');
              return;
            }
            if (/already registered/i.test(msg)) {
              showAuthError('ეს იმეილი უკვე დარეგისტრირებულია — დააჭირეთ ქვემოთ „შესვლა არსებული ანგარიშით“.');
              return;
            }
            showAuthError(msg);
            return;
          }
          if (data.session) {
            await onAuthSuccess(data.session);
          } else {
            // Email confirm required — try immediate sign-in
            const { data: d2, error: e2 } = await sb.auth.signInWithPassword({ email, password });
            if (e2 || !d2.session) {
              showAuthError('ანგარიში შეიქმნა. დაადასტურეთ იმეილი და შედით სისტემაში.');
              return;
            }
            await onAuthSuccess(d2.session);
          }
          return;
        }

        // Normal: sign in existing user (admin created in Supabase)
        const { data, error } = await sb.auth.signInWithPassword({ email, password });
        if (error) {
          showAuthError(error.message || 'იმეილი ან პაროლი არასწორია');
          return;
        }
        if (!data.session) {
          showAuthError('სესია ვერ შეიქმნა. შეამოწმეთ Supabase Auth პარამეტრები.');
          return;
        }
        await onAuthSuccess(data.session);
      } catch (e) {
        showAuthError(e.message || 'შესვლა ვერ მოხერხდა');
      } finally {
        if (btn && !keepDisabled) { btn.disabled = false; btn.style.opacity = '1'; }
      }
    }""",
    ),
    (
        "Reset auth form state cleanly in showAuthGate",
        """      const btn = document.getElementById('authSubmitBtn');
      if (btn && !pendingInviteToken) btn.textContent = 'Sign in';""",
        """      if (!pendingInviteToken) {
        setInviteUiState(null);
      } else {
        const clearBtn = document.getElementById('inviteClearBtn');
        if (clearBtn) clearBtn.classList.remove('hidden');
      }""",
    ),
    (
        "createInviteLink with max_uses & Boss invite list",
        """    async function createInviteLink() {
      if (!isBoss() || !sb) return;
      const token = 'inv_' + Math.random().toString(36).slice(2) + Date.now().toString(36);
      const { error } = await sb.from('invites').insert({
        token,
        created_by: currentUser.id
      });
      if (error) {
        toast(error.message);
        return;
      }
      const link = location.origin + location.pathname + '?invite=' + token;
      document.getElementById('inviteLinkInput').value = link;
      document.getElementById('inviteLinkBox').classList.remove('hidden');
      toast('Invite created');
    }""",
        """    async function createInviteLink() {
      if (!isBoss() || !sb) return;
      const maxInput = document.getElementById('inviteMaxUses');
      const maxUses = Math.max(1, Math.min(100, parseInt(maxInput?.value || '1', 10) || 1));
      if (maxInput) maxInput.value = String(maxUses);

      const token = 'inv_' + Math.random().toString(36).slice(2) + Date.now().toString(36);
      let { error } = await sb.from('invites').insert({
        token,
        created_by: currentUser.id,
        max_uses: maxUses
      });
      if (error && /max_uses/i.test(error.message || '')) {
        ({ error } = await sb.from('invites').insert({
          token,
          created_by: currentUser.id
        }));
      }
      if (error) {
        toast(error.message);
        return;
      }
      const link = location.origin + location.pathname + '?invite=' + token;
      document.getElementById('inviteLinkInput').value = link;
      document.getElementById('inviteLinkBox').classList.remove('hidden');
      toast('მოსაწვევი ბმული შეიქმნა');
      loadBossInvites(true);
    }""",
    ),
    (
        "Boss invite list loader, renderer and deleter",
        """    async function shareInviteNative() {
      const input = document.getElementById('inviteLinkInput');
      if (!input?.value) return;
      const text = 'Join our WildTrack team: ' + input.value;
      if (navigator.share) {
        try {
          await navigator.share({ title: 'WildTrack invite', text, url: input.value });
        } catch (e) {}
      } else {
        copyInviteLink();
      }
    }""",
        """    async function shareInviteNative() {
      const input = document.getElementById('inviteLinkInput');
      if (!input?.value) return;
      const text = 'Join our WildTrack team: ' + input.value;
      if (navigator.share) {
        try {
          await navigator.share({ title: 'WildTrack invite', text, url: input.value });
        } catch (e) {}
      } else {
        copyInviteLink();
      }
    }

    let bossInvitesCache = [];
    let bossInvitesFetching = false;
    let bossInvitesLoadedAt = 0;

    async function loadBossInvites(force = false) {
      if (!isBoss() || !sb) return;
      if (bossInvitesFetching) return;
      if (!force && Date.now() - bossInvitesLoadedAt < 5000) return;

      bossInvitesFetching = true;
      try {
        let rows = null;
        const { data, error } = await sb.rpc('list_team_invites');
        if (!error && Array.isArray(data)) {
          rows = data;
        } else {
          const res2 = await sb
            .from('invites')
            .select('*')
            .order('created_at', { ascending: false })
            .limit(30);
          if (!res2.error && Array.isArray(res2.data)) {
            rows = res2.data.map(r => ({
              ...r,
              max_uses: r.max_uses ?? 1,
              use_count: r.use_count ?? (r.used_by ? 1 : 0)
            }));
          }
        }
        if (rows) {
          bossInvitesCache = rows;
          bossInvitesLoadedAt = Date.now();
          renderBossInvites();
        }
      } catch (e) {
        console.warn('loadBossInvites', e);
      } finally {
        bossInvitesFetching = false;
      }
    }

    function formatShortInviteDate(iso) {
      if (!iso) return '';
      try {
        const d = new Date(iso);
        return d.toLocaleDateString('ka-GE', { day: '2-digit', month: '2-digit' }) + ' ' +
          d.toLocaleTimeString('ka-GE', { hour: '2-digit', minute: '2-digit' });
      } catch (_) {
        return '';
      }
    }

    function renderBossInvites() {
      const box = document.getElementById('bossInvitesList');
      if (!box) return;
      if (!bossInvitesCache.length) {
        box.innerHTML = '<div class="text-[11px] text-slate-400 py-2 text-center">შექმნილი ბმულები არ არის</div>';
        return;
      }
      const nowMs = Date.now();
      box.innerHTML = bossInvitesCache.map(inv => {
        const maxU = Math.max(1, Number(inv.max_uses || 1));
        const usedU = Math.max(Number(inv.use_count || 0), inv.used_by ? 1 : 0);
        const expMs = inv.expires_at ? new Date(inv.expires_at).getTime() : Infinity;
        const isUsedUp = usedU >= maxU;
        const isExpired = !isUsedUp && expMs <= nowMs;

        let badgeClass = 'free';
        let badgeText = maxU > 1 ? `თავისუფალია (${usedU}/${maxU})` : 'თავისუფალია';
        if (isUsedUp) {
          badgeClass = 'used';
          badgeText = maxU > 1 ? `გამოყენებულია (${usedU}/${maxU})` : 'გამოყენებულია';
        } else if (isExpired) {
          badgeClass = 'expired';
          badgeText = 'ვადაგასულია';
        }

        const who = inv.used_by_name || inv.used_by_email || '';
        const metaParts = [formatShortInviteDate(inv.created_at)];
        if (who && usedU > 0) metaParts.push(who);
        else if (!isUsedUp && !isExpired && inv.expires_at) {
          metaParts.push('ვადა: ' + formatShortInviteDate(inv.expires_at));
        }

        const safeTok = escapeHtml(inv.token || '');
        const safeId = escapeHtml(inv.id || '');
        const canShare = !isUsedUp && !isExpired;

        return `
          <div class="invite-item">
            <div class="grow min-w-0">
              <div class="flex items-center gap-1.5 flex-wrap">
                <span class="invite-status-pill ${badgeClass}">${badgeText}</span>
                <span class="font-mono text-[10px] text-slate-400 truncate">${safeTok}</span>
              </div>
              <div class="text-[10px] text-slate-400 mt-1 truncate">${escapeHtml(metaParts.filter(Boolean).join(' • '))}</div>
            </div>
            <div class="flex items-center gap-1 shrink-0">
              ${canShare ? `
                <button type="button" class="btn dark !min-h-[30px] !px-2 text-[11px]" data-inv-copy="${safeTok}" title="კოპირება">
                  <i data-lucide="copy" class="w-3.5 h-3.5"></i>
                </button>
              ` : ''}
              <button type="button" class="btn dark !min-h-[30px] !px-2 text-[11px] text-red-400" data-inv-del="${safeId}" title="წაშლა">
                <i data-lucide="trash-2" class="w-3.5 h-3.5"></i>
              </button>
            </div>
          </div>
        `;
      }).join('');

      box.querySelectorAll('[data-inv-copy]').forEach(btn => {
        btn.addEventListener('click', () => {
          const tok = btn.getAttribute('data-inv-copy');
          if (!tok) return;
          const link = location.origin + location.pathname + '?invite=' + tok;
          const inp = document.getElementById('inviteLinkInput');
          if (inp) inp.value = link;
          document.getElementById('inviteLinkBox')?.classList.remove('hidden');
          copyInviteLink();
        });
      });

      box.querySelectorAll('[data-inv-del]').forEach(btn => {
        btn.addEventListener('click', () => {
          const id = btn.getAttribute('data-inv-del');
          if (id) deleteBossInvite(id);
        });
      });

      lucide.createIcons();
    }

    async function deleteBossInvite(id) {
      if (!isBoss() || !sb || !id) return;
      if (!confirm('წავშალოთ ეს მოსაწვევი ბმული?')) return;
      let { error } = await sb.rpc('delete_team_invite', { p_id: id });
      if (error && /delete_team_invite/i.test(error.message || '')) {
        ({ error } = await sb.from('invites').delete().eq('id', id));
      }
      if (error) {
        toast(error.message);
        return;
      }
      toast('ბმული წაიშალა');
      await loadBossInvites(true);
    }""",
    ),
    (
        "Auto-load Boss invites inside renderTeam",
        """      const bossPanel = document.getElementById('bossInvitePanel');
      if (bossPanel) bossPanel.classList.toggle('hidden', !isBoss());""",
        """      const bossPanel = document.getElementById('bossInvitePanel');
      if (bossPanel) bossPanel.classList.toggle('hidden', !isBoss());
      if (isBoss() && (document.getElementById('teamScreen')?.classList.contains('active') || !bossInvitesLoadedAt)) {
        loadBossInvites();
      }""",
    ),
]


def main() -> int:
    project_dir = Path.cwd()
    index_path = project_dir / "index.html"
    sql_path = project_dir / "supabase_invite_fix.sql"

    sql_path.write_text(SQL_CONTENT, encoding="utf-8", newline="\n")
    print(f"[OK] Wrote SQL file: {sql_path}")

    if not index_path.is_file():
        print(f"[ERROR] index.html not found in: {project_dir}")
        return 1

    raw_bytes = index_path.read_bytes()
    is_crlf = b"\r\n" in raw_bytes
    text = raw_bytes.decode("utf-8").replace("\r\n", "\n")

    if MARKER in text:
        print("[SKIP] index.html already contains the invite fix. No changes made.")
        return 0

    for label, old, _ in PATCHES:
        count = text.count(old)
        if count != 1:
            print(f"[ERROR] Patch '{label}' expected 1 match, found {count}. Aborted safely (index.html untouched).")
            return 1

    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    backup_path = Path(tempfile.gettempdir()) / f"wildtrack_index_{stamp}.html.bak"
    shutil.copy2(index_path, backup_path)
    print(f"[OK] Backup saved outside deploy dir: {backup_path}")

    updated = text
    for label, old, new in PATCHES:
        updated = updated.replace(old, new, 1)
        print(f"[OK] Applied: {label}")

    line_ending = "\r\n" if is_crlf else "\n"
    with open(index_path, "w", encoding="utf-8", newline=line_ending) as f:
        f.write(updated)

    print("[DONE] index.html updated cleanly.")
    print("[NEXT] 1) Run supabase_invite_fix.sql in Supabase Dashboard -> SQL Editor.")
    print("[NEXT] 2) Deploy to Cloudflare (e.g. npx wrangler deploy).")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
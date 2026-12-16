-- WildTrack: Pre-signup invite validation + max_uses (default 1) + Boss invite list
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

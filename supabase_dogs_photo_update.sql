-- WildTrack: dog photo support
-- Run in Supabase SQL Editor

-- 1) Add photo_url column (stores storage path preferred, or public URL)
ALTER TABLE public.dogs
  ADD COLUMN IF NOT EXISTS photo_url text;

COMMENT ON COLUMN public.dogs.photo_url IS
  'Path inside wildtrack-media bucket (e.g. {user_id}/dogs/{dog_id}.jpg) or legacy URL';

-- 2) Ensure media bucket exists (safe if already created for waypoints)
INSERT INTO storage.buckets (id, name, public)
VALUES ('wildtrack-media', 'wildtrack-media', false)
ON CONFLICT (id) DO NOTHING;

-- 3) Storage policies (adjust if you already have equivalent policies)
-- Authenticated users can upload/read their own folder
DO $$
BEGIN
  IF NOT EXISTS (
    SELECT 1 FROM pg_policies
    WHERE schemaname = 'storage' AND tablename = 'objects' AND policyname = 'wildtrack_media_select_own'
  ) THEN
    CREATE POLICY wildtrack_media_select_own ON storage.objects
      FOR SELECT TO authenticated
      USING (bucket_id = 'wildtrack-media' AND (storage.foldername(name))[1] = auth.uid()::text);
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_policies
    WHERE schemaname = 'storage' AND tablename = 'objects' AND policyname = 'wildtrack_media_insert_own'
  ) THEN
    CREATE POLICY wildtrack_media_insert_own ON storage.objects
      FOR INSERT TO authenticated
      WITH CHECK (bucket_id = 'wildtrack-media' AND (storage.foldername(name))[1] = auth.uid()::text);
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_policies
    WHERE schemaname = 'storage' AND tablename = 'objects' AND policyname = 'wildtrack_media_update_own'
  ) THEN
    CREATE POLICY wildtrack_media_update_own ON storage.objects
      FOR UPDATE TO authenticated
      USING (bucket_id = 'wildtrack-media' AND (storage.foldername(name))[1] = auth.uid()::text);
  END IF;

  IF NOT EXISTS (
    SELECT 1 FROM pg_policies
    WHERE schemaname = 'storage' AND tablename = 'objects' AND policyname = 'wildtrack_media_delete_own'
  ) THEN
    CREATE POLICY wildtrack_media_delete_own ON storage.objects
      FOR DELETE TO authenticated
      USING (bucket_id = 'wildtrack-media' AND (storage.foldername(name))[1] = auth.uid()::text);
  END IF;
END $$;

-- Optional: allow team members to read dog photos of same team
-- (only needed if dogs are shared across team; signed URLs already work for uploader)

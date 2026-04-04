"""YouTube channel scraper using youtube-transcript-api and yt-dlp."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from ct.ingest.base import BaseScraper, RawContent
from ct.ingest.registry import register


@register("youtube")
class YouTubeScraper(BaseScraper):
    """Scrape YouTube channel videos and extract transcripts."""

    def fetch_new(self, since: datetime) -> list[RawContent]:
        channel_id = self.config.get("channel_id", "")
        max_videos = self.config.get("max_videos", 20)

        videos = self._list_videos(channel_id, max_videos)
        results: list[RawContent] = []

        for video in videos:
            upload_date = video.get("upload_date")
            if not upload_date:
                continue
            try:
                vdate = datetime.strptime(upload_date, "%Y%m%d")
            except ValueError:
                continue

            if vdate <= since:
                continue

            video_id = video["id"]
            transcript = self._get_transcript(video_id)
            if not transcript:
                continue

            results.append(
                RawContent(
                    source_id=self.source_id,
                    source_type="youtube",
                    content_id=video_id,
                    title=video.get("title", ""),
                    date=vdate,
                    body=transcript,
                    url=f"https://www.youtube.com/watch?v={video_id}",
                    language=self.config.get("language", "ko"),
                    metadata={
                        "duration": video.get("duration"),
                        "view_count": video.get("view_count"),
                    },
                )
            )

        return results

    def _list_videos(self, channel_id: str, max_count: int) -> list[dict[str, Any]]:
        """List recent videos from a channel using yt-dlp."""
        import yt_dlp

        url = f"https://www.youtube.com/channel/{channel_id}/videos"
        opts = {
            "quiet": True,
            "no_warnings": True,
            "extract_flat": False,
            "playlistend": max_count,
            "skip_download": True,
            "ignoreerrors": True,
        }

        with yt_dlp.YoutubeDL(opts) as ydl:
            result = ydl.extract_info(url, download=False)
            if not result:
                return []
            entries = result.get("entries") or []
            return [e for e in entries if e is not None]

    def _get_transcript(self, video_id: str) -> str:
        """Get transcript text for a video."""
        from youtube_transcript_api import YouTubeTranscriptApi
        from youtube_transcript_api._errors import (
            NoTranscriptFound,
            TranscriptsDisabled,
            VideoUnavailable,
        )

        try:
            transcripts = YouTubeTranscriptApi.list_transcripts(video_id)
            # Prefer Korean, fall back to auto-generated, then any
            try:
                transcript = transcripts.find_transcript(["ko"])
            except Exception:
                try:
                    transcript = transcripts.find_generated_transcript(["ko", "en"])
                except Exception:
                    # Take first available
                    transcript = next(iter(transcripts))

            segments = transcript.fetch()
            return "\n".join(seg.get("text", seg.text if hasattr(seg, "text") else str(seg)) for seg in segments)

        except (NoTranscriptFound, TranscriptsDisabled, VideoUnavailable):
            return ""
        except Exception:
            return ""

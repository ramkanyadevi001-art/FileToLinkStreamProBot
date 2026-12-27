"""
Track Probe Service - Discovers duration and audio/video/subtitle tracks.
ffprobe reads the file through this server's own Range endpoint, so it fetches only
the parts it needs (including an MP4 index stored at the end) and writes no temp files.
"""
import asyncio
import json
import logging

from app.streamer.engine import ffmpeg_input

logger = logging.getLogger(__name__)

PROBE_TIMEOUT = 90
TEXT_SUBTITLES = {"subrip", "srt", "ass", "ssa", "mov_text", "webvtt", "text"}


def _failed(error: str) -> dict:
    return {"video_tracks": [], "audio_tracks": [], "subtitle_tracks": [],
            "has_multiple_audio": False, "duration": None, "error": error}


async def probe_tracks(url: str) -> dict:
    command = ["ffprobe", "-v", "error", "-print_format", "json", "-show_streams", "-show_format",
               *ffmpeg_input(url)]
    process = None
    try:
        process = await asyncio.create_subprocess_exec(
            *command, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.PIPE)
        stdout, stderr = await asyncio.wait_for(process.communicate(), PROBE_TIMEOUT)
        if process.returncode != 0:
            logger.error("ffprobe failed (code %s): %s", process.returncode, stderr.decode(errors="replace")[:500])
            return _failed("Could not read this file's tracks")
        return _parse_probe_data(json.loads(stdout))
    except Exception as e:
        logger.error("Track probing failed: %s: %s", type(e).__name__, e)
        return _failed("Could not read this file's tracks")
    finally:
        if process and process.returncode is None:
            process.kill()
            await process.wait()


def _parse_probe_data(probe_data: dict) -> dict:
    """
    Parse raw ffprobe JSON into organized track lists.
    """
    video_tracks = []
    audio_tracks = []
    subtitle_tracks = []
    
    audio_index = 0  # Separate counter for audio-only index
    subtitle_index = 0
    
    for stream in probe_data.get('streams', []):
        codec_type = stream.get('codec_type', '')
        tags = stream.get('tags', {})
        
        if stream.get('disposition', {}).get('attached_pic'):
            continue  # cover art is not a video track

        # Extract common metadata
        language = tags.get('language', 'und')
        title = tags.get('title', '')
        
        if codec_type == 'video':
            video_tracks.append({
                "index": stream.get('index', 0),
                "codec": stream.get('codec_name', 'unknown'),
                "width": stream.get('width', 0),
                "height": stream.get('height', 0),
                "fps": _parse_fps(stream.get('r_frame_rate', '0/1')),
                "language": language,
                "title": title,
            })
            
        elif codec_type == 'audio':
            # Build a display label
            label = _build_audio_label(language, title, stream)
            
            audio_tracks.append({
                "index": stream.get('index', 0),       # Absolute stream index
                "audio_index": audio_index,              # Audio-only index (for -map 0:a:N)
                "codec": stream.get('codec_name', 'unknown'),
                "channels": stream.get('channels', 2),
                "channel_layout": stream.get('channel_layout', ''),
                "sample_rate": stream.get('sample_rate', ''),
                "bit_rate": stream.get('bit_rate', ''),
                "language": language,
                "title": title,
                "label": label,
            })
            audio_index += 1
            
        elif codec_type == 'subtitle':
            subtitle_tracks.append({
                "subtitle_index": subtitle_index,        # For -map 0:s:N
                "text": stream.get('codec_name') in TEXT_SUBTITLES,
                "index": stream.get('index', 0),
                "codec": stream.get('codec_name', 'unknown'),
                "language": language,
                "title": title,
            })
            subtitle_index += 1

    try:
        duration = float(probe_data.get('format', {}).get('duration'))
    except (TypeError, ValueError):
        duration = None

    return {
        "video_tracks": video_tracks,
        "audio_tracks": audio_tracks,
        "subtitle_tracks": subtitle_tracks,
        "has_multiple_audio": len(audio_tracks) > 1,
        "duration": duration,
    }


def _build_audio_label(language: str, title: str, stream: dict) -> str:
    """
    Build a user-friendly label for an audio track.
    e.g. "English (AAC 5.1)" or "Hindi - Dubbed (AAC Stereo)"
    """
    # Language name mapping
    lang_names = {
        'eng': 'English', 'hin': 'Hindi', 'jpn': 'Japanese',
        'kor': 'Korean', 'spa': 'Spanish', 'fre': 'French',
        'fra': 'French', 'ger': 'German', 'deu': 'German',
        'ita': 'Italian', 'por': 'Portuguese', 'rus': 'Russian',
        'ara': 'Arabic', 'chi': 'Chinese', 'zho': 'Chinese',
        'tam': 'Tamil', 'tel': 'Telugu', 'kan': 'Kannada',
        'mal': 'Malayalam', 'ben': 'Bengali', 'mar': 'Marathi',
        'guj': 'Gujarati', 'pan': 'Punjabi', 'urd': 'Urdu',
        'und': 'Unknown',
    }
    
    lang_display = lang_names.get(language, language.upper() if language else 'Unknown')
    
    codec = stream.get('codec_name', '').upper()
    channels = stream.get('channels', 2)
    
    # Channel layout label
    if channels >= 8:
        ch_label = '7.1'
    elif channels >= 6:
        ch_label = '5.1'
    elif channels == 2:
        ch_label = 'Stereo'
    elif channels == 1:
        ch_label = 'Mono'
    else:
        ch_label = f'{channels}ch'
    
    parts = [lang_display]
    if title and title.lower() != language:
        parts.append(f'- {title}')
    parts.append(f'({codec} {ch_label})')
    
    return ' '.join(parts)


def _parse_fps(fps_str: str) -> float:
    """Parse FFmpeg frame rate string like '24000/1001' into a float."""
    try:
        if '/' in fps_str:
            num, den = fps_str.split('/')
            return round(float(num) / float(den), 2)
        return float(fps_str)
    except (ValueError, ZeroDivisionError):
        return 0.0

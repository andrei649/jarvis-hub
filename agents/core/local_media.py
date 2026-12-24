"""What ffmpeg may open when it reads a media file for the hub.

ffmpeg looks at a file's content, not its name. A text file called ``clip.mp4`` that is really a
DASH manifest makes it fetch the addresses in it, even with ``-protocol_whitelist file``. So the
kinds of file are named: containers and pictures that carry their own content, and no manifest,
playlist or session description.
"""

from __future__ import annotations

FORMATS = ("mov,mp4,m4a,3gp,3g2,mj2,matroska,webm,avi,mpeg,mpegts,mpegvideo,m4v,h264,hevc,flv,asf,ogg,"
           "wav,mp3,aac,flac,gif,apng,image2,png_pipe,jpeg_pipe,webp_pipe,bmp_pipe,tiff_pipe,jpegxl_pipe,"
           "yuv4mpegpipe")
#: Goes before each ``-i`` of ffmpeg and ffprobe.
LOCAL_INPUT = ("-protocol_whitelist", "file,pipe", "-format_whitelist", FORMATS)

__all__ = ["FORMATS", "LOCAL_INPUT"]

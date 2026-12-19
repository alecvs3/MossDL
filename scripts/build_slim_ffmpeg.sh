#!/usr/bin/env bash
# Reproducible LGPLv3+ slim FFmpeg configure helper for MossDL.
# See docs/SLIM_FFMPEG.md for rationale and verified call-site inventory.
#
# Usage (from an FFmpeg source tree inside MSYS2/Linux/macOS build env):
#   PREFIX=/opt/mossdl-ffmpeg bash /path/to/scripts/build_slim_ffmpeg.sh
#
# Produces a static `ffmpeg` binary (~15-20 MB) with zero video encoders,
# zero ffplay/ffprobe, and full support for MossDL's mux/remux/HLS/audio/tag flows.

set -euo pipefail

PREFIX="${PREFIX:-$PWD/out}"
TLS_FLAG=""
case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) TLS_FLAG="--enable-schannel" ;;
  Darwin*)              TLS_FLAG="--enable-securetransport" ;;
  Linux*)               TLS_FLAG="--enable-mbedtls" ;;
  *) echo "Unsupported OS: $(uname -s)" >&2; exit 1 ;;
esac

# Optional extra configure flags (e.g. cross-compile --arch/--target-os/--cross-prefix).
EXTRA_FLAGS=("$@")

./configure \
  --prefix="$PREFIX" \
  --disable-everything \
  --enable-ffmpeg \
  --disable-ffplay \
  --disable-ffprobe \
  --disable-doc \
  --disable-htmlpages \
  --disable-manpages \
  --disable-podpages \
  --disable-txtpages \
  --disable-avdevice \
  --disable-postproc \
  --disable-debug \
  --disable-symver \
  --enable-small \
  --enable-static \
  --disable-shared \
  --enable-version3 \
  --enable-libmp3lame \
  --enable-libopus \
  --enable-zlib \
  --enable-network \
  "$TLS_FLAG" \
  --enable-protocol=file,http,https,tls,tcp,crypto,hls,pipe,data \
  --enable-demuxer=mov,matroska,mp3,flac,ogg,aac,wav,mpegts,hls,webvtt,srt,ass,image2,jpeg_pipe,png_pipe,webp_pipe \
  --enable-muxer=mp4,mov,ipod,matroska,webm,mp3,flac,ogg,opus,adts,wav,mpegts,webvtt,srt,ass \
  --enable-parser=h264,hevc,vp8,vp9,av1,aac,aac_latm,mpegaudio,flac,opus,vorbis,ac3,eac3,mjpeg,png,webp \
  --enable-bsf=aac_adtstoasc,extract_extradata,h264_mp4toannexb,hevc_mp4toannexb,vp9_superframe,vp9_raw_reorder,av1_frame_split,av1_frame_merge,dump_extra,chomp \
  --enable-decoder=aac,aac_latm,mp3,mp3float,opus,libopus,vorbis,flac,alac,ac3,eac3,pcm_s16le,pcm_s16be,pcm_s24le,pcm_s32le,pcm_f32le,pcm_u8,h264,hevc,vp8,vp9,av1,mjpeg,png,webp,webvtt,srt,subrip,ass,ssa,mov_text \
  --enable-encoder=libmp3lame,aac,flac,libopus,mov_text,srt,subrip,ass,ssa,webvtt \
  --enable-filter=abuffer,abuffersink,aformat,anull,aresample,buffer,buffersink,format,null \
  "${EXTRA_FLAGS[@]}"

echo "Configured slim LGPLv3+ FFmpeg -> $PREFIX (TLS: $TLS_FLAG)"
echo "Run: make -j\$(nproc) && make install"

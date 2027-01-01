#!/usr/bin/env bash
# Serves the iframe test page: top frame on :8701, player frame on :8702 (cross-origin).
#   ./test/serve.sh                 # downloads a 3-min Japanese comedy (manzai) clip as the sample
#   ./test/serve.sh my-anime.mp4 [subs.en.vtt]   # your own Japanese clip (+ optional English subs)
set -euo pipefail
cd "$(dirname "$0")"
if [ $# -ge 1 ]; then
  ln -sf "$(realpath "$1")" sample.mp4
elif [ ! -e sample.mp4 ] && curl -sfL -o /tmp/japam-manzai.mp3 \
    "https://huggingface.co/datasets/kotoba-tech/kotoba-whisper-eval/resolve/main/audio/manzai1.mp3"; then
  echo "[test] building sample.mp4 from a public Japanese manzai recording (first 3 min)"
  ffmpeg -loglevel error -y -f lavfi -i "color=c=0x1b2333:s=1280x720:r=25" -i /tmp/japam-manzai.mp3 \
    -t 180 -shortest -c:v libx264 -pix_fmt yuv420p -c:a aac sample.mp4
  rm -f /tmp/japam-manzai.mp3
elif [ ! -e sample.mp4 ]; then
  echo "[test] offline: generating robotic sample.mp4 with espeak-ng + ffmpeg"
  tmp=$(mktemp -d)
  i=0
  for s in "こんにちは。今日はいい天気ですね。" "ちょっと待って、どこに行くの？" "私は絶対に諦めない！" "お腹が空いたから、ラーメンを食べに行こう。"; do
    espeak-ng -v ja -s 135 -w "$tmp/$i.wav" "$s"; i=$((i+1))
  done
  ffmpeg -loglevel error -y -f lavfi -i anullsrc=r=22050:cl=mono -t 1.5 "$tmp/gap.wav"
  printf "file '%s'\n" "$tmp/gap.wav" "$tmp/0.wav" "$tmp/gap.wav" "$tmp/1.wav" "$tmp/gap.wav" "$tmp/2.wav" "$tmp/gap.wav" "$tmp/3.wav" "$tmp/gap.wav" > "$tmp/list.txt"
  ffmpeg -loglevel error -y -f concat -safe 0 -i "$tmp/list.txt" "$tmp/all.wav"
  ffmpeg -loglevel error -y -f lavfi -i "color=c=0x1b2333:s=1280x720:r=25" -i "$tmp/all.wav" \
    -shortest -c:v libx264 -pix_fmt yuv420p -c:a aac sample.mp4 2>/dev/null \
  || ffmpeg -loglevel error -y -f lavfi -i "color=c=0x1b2333:s=1280x720:r=25" -i "$tmp/all.wav" -shortest -c:v libvpx -c:a libvorbis sample.mp4
  rm -rf "$tmp"
fi
# Also publish the sample as HLS (like real anime sites); the player requests it so Japam can find it.
if [ ! -e hls/index.m3u8 ] || [ sample.mp4 -nt hls/index.m3u8 ]; then
  rm -rf hls && mkdir hls
  ffmpeg -loglevel error -y -i sample.mp4 -c copy -f hls -hls_time 6 -hls_playlist_type vod hls/index.m3u8 \
    || ffmpeg -loglevel error -y -i sample.mp4 -c:v libx264 -c:a aac -f hls -hls_time 6 -hls_playlist_type vod hls/index.m3u8
fi
# English soft subs: real ones for the bundled manzai sample; pass your own as 2nd arg.
if [ $# -ge 2 ]; then cp "$2" sample.en.vtt
elif [ $# -eq 0 ]; then cp manzai.en.vtt sample.en.vtt
else [ -e sample.en.vtt ] || printf 'WEBVTT\n\n00:00:00.000 --> 00:00:05.000\n(no English subtitles for this clip)\n' > sample.en.vtt
fi
echo "[test] open http://127.0.0.1:8701/  (Ctrl+C to stop)"
exec python3 serve.py 8701 8702

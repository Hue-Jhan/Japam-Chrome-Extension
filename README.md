# 🎌 Japam | Live Romaji Subtitles

Chrome extension that puts Romaji (and Japanese) subtitles on top of anime and any Japanese video in the browser, right above the site's English subs. Everything runs locally on your CPU with open speech models (no accounts, API keys, anything). Vibecoded with Opus 5.5.

<img src="media/japam.png" width="900" />

# 🍙 Japam

This extension takes the audio as soon as you start it and hit play, and starts writing down what they say in Japanese, turns it into Romaji and shows it on the video, synced with the audio. 

You might wanna pause the video for a few seconds so the transcription gets ahead of the video and the subs show up on time. After a few minutes the whole episode is done and the model gets kicked out of RAM. If the stream can't be read (DRM, weird players) it falls back to listening to the tab, about 1 second behind.

Works on players inside iframes too (most anime sites hide the player in an iframe from another domain), in fullscreen, and keeps working when you switch to the next episode.

### Features

- **Romaji + Japanese subs** on the video, above the English ones. Drag them up or down, change size, split long lines.
- **Click any word** to see its meaning from an offline dictionary (JMdict), the video pauses while the card is open. ☆ saves it to your favourites.
- **Side panel** (Chrome's sidebar) with:
  - **History**: every line of the episode ordered by time, the current one highlighted, hover a line to see the English sub.
  - **Favourites**: search, drag to reorder, select many (Shift, Ctrl+A), delete, export to a TSV file for Anki or Excel.
- **Pick the model**: Whisper turbo, large-v3, small, Kotoba-Whisper or ReazonSpeech. The slow, accurate ones show quick draft lines first and replace them when they catch up.
- **Video picker**: if a page has more than one video (ads, trailers, two players) you choose which one gets transcribed from the popup.
- **"minutes ready" badge** in the corner of the video, shows how far ahead the subs are done.
- **Stop model, keep subs**: frees the RAM but the subs made so far stay on the page until you close the tab.
- **Storage settings**: see where your stuff is saved and how big it is, open the folder, clear the history, clear the log, delete models you don't use.
- **No background server**: the speech server only runs while you use Japam and shuts down 3 minutes after.
- Dark theme, shortcut **Alt+Shift+R** to start.

# 🖥️ Code

Two parts: the extension (JavaScript, Chrome Manifest V3) that finds the video and draws the subs, and a small Python server on your computer that does the AI part.

**Extension:** `background.js` watches the network requests of the tab to catch the video streams and keeps track of which frame has the player. `content.js` runs inside every frame, finds the `<video>`, reports it, and draws the subtitles in a shadow DOM so the site's CSS can't mess them up. The popup and the side panel talk to the background through messages. For live mode `offscreen.js` captures the tab audio and sends it to the server over a WebSocket.

**Server:** aiohttp server on `127.0.0.1` only, chrome launches it through native messaging (`host.py`) when you press Start, with a new secret token every time, and it dies together with Chrome. In ahead mode `media.py` downloads the HLS segments with the same headers your browser used and pipes them to ffmpeg, `ahead.py` runs two lanes at once, a fast one with ReazonSpeech for draft lines near where you are, and one with the model you picked for the final lines.

**AI:** Silero VAD cuts the audio where people talk, then a speech model turns each piece into Japanese text:

| Model | Speed (i7-13620H, CPU) | RAM | Notes |
|---|---|---|---|
| Whisper turbo | 3.2x real time | 2.1 GB | best balance, default |
| Kotoba-Whisper v2 | 2.6x | 1.9 GB | Whisper trained more on Japanese |
| Whisper large-v3 | slower than real time | 3.7 GB | most accurate, start it early and let it work |
| Whisper small | ~2x | 0.8 GB | light but misreads a lot |
| ReazonSpeech | 26x | 0.5 GB | instant, used for live mode and draft lines |

Whisper runs with faster-whisper (int8), ReazonSpeech and the VAD with sherpa-onnx. Before loading a model it checks free RAM and refuses if it would leave less than 1.5 GB (it crashed my pc once). The Japanese text is split into words with fugashi + unidic, turned into Romaji with cutlet, and words are looked up in JMdict stored in SQLite.

Your favourites are in `server/data/favorites.sqlite`, the history only lives in Chrome's memory and is gone when you close the tab, Whisper models go in `~/.cache/huggingface`. The server only accepts requests with the token and ignores web pages. The stream links it downloads come from websites, so it only accepts normal web links: a malicious (or hacked) site can't hand it a link to a file on your disk, or to your router and other devices on your home network, instead of a video.

```
install.sh · start.sh    setup / run the server by hand
extension/               background.js · content.js · popup · sidepanel · offscreen.js
server/japam/            server.py · host.py · ahead.py · media.py · asr.py · pipeline.py
                         text.py (romaji) · dictionary.py · favorites.py · storage.py
server/tests/            pytest
test/                    local test pages (iframe player, episode switching)
```

### Requirements

- **Linux** (made on Fedora). Mac and Windows not supported because f°°k them thats why.
- Chrome or Chromium 116+ (Brave works too).
- Python 3.11 to 3.13 and `ffmpeg`.
- 2 GB of free RAM for the default model, about 4 GB for Whisper large-v3. No GPU needed.
- About 250 MB of disk, plus 0.5 to 3 GB for each Whisper model.
- Sites with DRM (Netflix, Crunchyroll) can't be downloaded, there it falls back to live mode (still runs fine on CPU).

### Installing

```bash
git clone https://github.com/Hue-Jhan/Japam-Chrome-Extension && cd Japam-Chrome-Extension
./install.sh
```

This makes a Python venv in `server/.venv`, downloads the VAD, ReazonSpeech and the dictionary (~200 MB, once), and registers the helper with Chrome. Then go to `chrome://extensions`, turn on Developer mode, **Load unpacked** and pick the `extension/` folder. Whisper models download the first time you select them.

Play a video, click the Japam icon, press **Start**. The icon badge says SYNC if it's transcribing ahead or ON if it's listening live. If you move the folder, run `./install.sh` again (Chrome gives the extension a new ID), `./install.sh --uninstall` removes the helper.

If nothing shows up, reload the video tab once after installing, and check `server/data/server.log`. If it transcribes the wrong video, pick the right one in the popup under Video.

If anything gets weird or glitchy (subs stuck, missing, out of sync...), just press Stop, duplicate the tab, close the old one and press Start again in the new one, that fixes pretty much everything.

### Testing

```bash
./start.sh --test        # server tests (pytest)
./start.sh               # run the server by hand on :8765, Ctrl+C to stop
./test/serve.sh          # test pages on http://127.0.0.1:8701/ and /episodes.html
cd server && .venv/bin/python -m japam.transcribe_file clip.mkv --seconds 120 --engine whisper-turbo
```

`test/serve.sh` downloads a 3 minute public Japanese comedy clip to test with, or you can give it your own: `./test/serve.sh my-anime.mp4 subs.en.vtt`. `episodes.html` fakes switching episodes the way anime sites do, with a late loading stream and an ad iframe.

### Credits

[JMdict](https://www.edrdg.org/jmdict/j_jmdict.html) by EDRDG ([CC BY-SA 4.0](https://www.edrdg.org/edrdg/licence.html)), [faster-whisper](https://github.com/SYSTRAN/faster-whisper), [Whisper](https://github.com/openai/whisper), [Kotoba-Whisper](https://huggingface.co/kotoba-tech), [sherpa-onnx](https://github.com/k2-fsa/sherpa-onnx), [ReazonSpeech](https://research.reazon.jp/projects/ReazonSpeech/), Silero VAD, [fugashi](https://github.com/polm/fugashi), [unidic-lite](https://github.com/polm/unidic-lite), [cutlet](https://github.com/polm/cutlet). MIT license, models and dictionary keep their own.

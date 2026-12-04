# Screen Narrator user manual

Click the headphones icon in the Omarchy bar to open reading controls; once the reader service is running, right-click it to start or stop reading directly (while the service is stopped, right-click opens the popup first so you see where text goes). In the popup, **▶ Start**, **❚❚ Pause** and **■ Stop** sit right under the summary. Start begins OCR narration of the active window, which then stays the book: you can work in other windows meanwhile, even over it, and the page is still read; the next page is turned once the book has the focus again (the reader waits with **Waiting for the reading window**). Closing the book stops reading. Stop ends it. Pause/Resume controls playback and Read again restarts with the window that has the focus now. Closing the popup leaves narration running.

Choose voice and text language (51 languages); set the reading speed (0.60×–2.00×) with the slider under the Start button: drag, click or scroll, or Tab to it and use ←/→; it is saved when you let go. Reading controls save immediately; provider setup applies after a successful test and Use provider. Enable following page changes, Kindle cropping, PDF page detection, page turning and passage highlighting as needed. Select area closes the popup before region selection; Reset area clears it.

The integrated User Manual explains these controls in section cards. Existing reader shortcuts continue to work; this plugin does not install or replace shortcuts. The application launcher opens the bar popup. Speech engines and OCR run in the reader service (`ocrvox.service`).

The **Panel** group sets the popup's **Corners** (like windows, 6 px, 12 px or square) and **F12 saves a screenshot** (on by default). With it on, F12 (no Ctrl, Shift, Alt or Super) saves a picture of the popup only, drawn by Qt, to `~/Pictures/Screen Narrator/` (owner-only folder, `0600` files) and asks *What is wrong? (optional)*; Enter or Done saves the note next to it as `.txt`, Esc skips it. Screen Narrator does not send it anywhere. See the README for details.

## Provider, voice and audio output

The main panel always shows the **active provider**, voice, language and readiness.
**Speech provider** opens setup for your choice; it does not switch immediately.
**Voice / speaker** selects a voice for the active provider. **Audio output** selects
speakers or headphones for every engine. **System default** follows the desktop
output. A disconnected selected device requires reconnection or another selection;
playback does not silently move to a different output. **Reading options** expands
Kindle, following, highlighting and reading-area controls.

## Add or switch a provider

Open **Add / manage speech providers…** and follow **Set up → Test provider voice →
Use provider**. The test speaks a short sample without OCR or page turns. Setup,
file browsing and testing keep the current provider selected. **Use provider**
becomes available after a successful test and saves the new selection.

- **Kokoro:** choose the reading language and **Install Kokoro voice & reader**.
  Kokoro speaks English (US and British voices), German (Martin), Spanish, French,
  Italian, Brazilian Portuguese, Hindi, Japanese and Mandarin Chinese. Japanese adds a
  pronunciation dictionary (misaki with UniDic, about 270 MB) that reads kanji correctly.
  Downloads are about 330–354 MB plus runtime packages, verified with SHA256.
  No llama.cpp or Ollama is needed. Repair is available for installed languages.
- **Piper:** choose the reading language, then **Install / repair Piper voice &
  reader**. Piper has one curated voice for each language except Japanese, from Arabic
  to Vietnamese. The installer uses a separate
  Python runtime with pinned Piper 1.8.0, downloads the voice (60–122 MB), verifies the model and configuration
  using SHA256, and checks speech generation. It preserves the active voice and
  existing reader packages. Existing Piper voices remain available.
- **Qwen:** follow the four-file checklist for an existing llama.cpp TTS runner,
  compatible 1.7B backbone, audio projection and WAV speaker recording. Files are
  drafted until activation. Automatic Qwen downloads are not provided. Chat models
  in Ollama or a chat server do not supply a speech voice.
- **Speech server:** enter a server address, speech model, voice and optional token,
  then test and activate the connection. The server receives the text being read and
  may charge for speech; the popup names it with its address. It may pass the text on to other services (for example a cloud model); Screen Narrator cannot check this.

Setup displays progress and supports cancellation outside system package
transactions. Retry reuses verified downloads. Missing system packages request
system authorization. Reader updates keep backups, models, voices and preferences.
Installing another language does not change the active provider or language.
Setup also installs the Tesseract OCR data for the chosen language
(`tesseract-data-<code>`). If Kokoro has no voice for a language, the popup offers
Piper instead, and the reverse. Thai and Lithuanian are not offered yet, because no
Kokoro or Piper voice pronounces them correctly. A speech server can still read any language
your OCR data supports.

**Advanced · files & maintenance** contains manual Piper/Qwen paths, Kokoro model
update checks, and active speech-server model discovery and token clearing.

German Kokoro source: [German Martin ONNX](https://huggingface.co/Godelaune/Kokoro-82M-ONNX-German-Martin).
English Kokoro source: [Kokoro ONNX model files](https://github.com/thewh1teagle/kokoro-onnx/releases/tag/model-files-v1.0).
Piper sources: [Piper runtime](https://github.com/OHF-Voice/piper1-gpl),
[Piper voice models and their model cards](https://huggingface.co/rhasspy/piper-voices).
Whisper is speech recognition, so it is not offered as a reading voice.

## Reading PDFs

1. Open the PDF in Evince (GNOME Document Viewer) or Papers. Any zoom works; a larger zoom
   gives the OCR more pixels per letter.
2. Keep the viewer focused and press **▶ Start**.
3. Only the page is read. The toolbar, thumbnails and the next page are skipped, and page
   numbers at the top or bottom ("12", "- 12 -", "Page 3", "Seite 3 von 10") are not spoken.
4. With **Turn Kindle and PDF pages after reading** on, the next page follows automatically.
   The page turns only while the book window has the focus: a key sent to an unfocused window
   would tell it which keys are held in the app you are using. Click the book to continue.
   Kindle ignores keys while one of its buttons (such as **>**) has the focus. If the page does
   not turn, turn it yourself (a click on the page margin also gives Kindle the keyboard back)
   and reading goes on.
   A page taller than the window is scrolled down first. After the last page the reader turns
   off and shows **End of document**.

Turn off **Read only the page in PDF viewers** if a document has no visible page border (for
example dark slides); the whole window is read then. Other PDF viewers and browser PDF tabs are
read as normal windows, without page turning.

## Translation (optional)

Translation is **off** by default. When it is on, the reader recognizes the text in
the *text language* and speaks it in the *Speak in* language: for example German
pages read in Japanese, or Russian pages read in English. Any two of the 51
languages work.

1. **Voice for the spoken language.** Open **Add / manage speech providers…**. While
   translation is on, setup installs and tests voices for the spoken language.
2. **Translator.** Open **Translation**, choose *Speak in* and one translator:

   **A. An LLM server you run or choose** (best quality; a GPU helps). Any
   OpenAI-compatible chat server works. It receives the recognized text; the popup
   names it with its address (for example *llama-server at 127.0.0.1:8080*). It may
   pass the text on to other services (for example a cloud model); Screen Narrator
   cannot check this.

   | Server | Install | Start | Choose |
   | --- | --- | --- | --- |
   | llama.cpp | `sudo pacman -S llama-cpp`, or a GPU build from the [llama.cpp releases](https://github.com/ggml-org/llama.cpp/releases) | `llama-server -m ~/models/<model>.gguf --port 8080` | Server: llama.cpp |
   | LM Studio | [lmstudio.ai](https://lmstudio.ai) | load a chat model, **Developer → Start server** (port 1234) | Server: LM Studio |
   | Ollama | `sudo pacman -S ollama` | `ollama serve`, then `ollama pull gemma3` | Server: Ollama |

   Use an instruct/chat model; 2–4B models (Gemma, Qwen, Llama) translate well
   enough for reading along, larger ones read more naturally. **Refresh models**
   lists what the server offers. A token is needed only for servers that require
   one. A server that is not on a loopback address must use HTTPS. On a loopback address
   (127.0.0.1, ::1, localhost) the listener must belong to your user account
   (`ollama serve`, not the system `ollama` service), or nothing is sent; this check only
   keeps another account's listener from getting the text, it says nothing about where
   the server sends it. Models are listed only when you press **Refresh models**.

   **B. NLLB-200.** **Install NLLB-200 translator** downloads Meta's NLLB-200
   1.3B model (OpenNMT CTranslate2 conversion, about 1.4 GB, SHA256-verified) and a
   small runtime. The reader runs it on the CPU itself, without a server. Its license is
   **CC-BY-NC 4.0: non-commercial use only**.
3. **Test translation** translates a sample sentence and shows the result without
   speaking. Then press **▶ Start** as usual.

Each passage is translated just before it is spoken, while the previous one plays.
Highlighting marks the original sentence. If the translator fails, reading stops
with the server's message; turn translation off to read in the text language again.

## Online speech providers

Open **Add / manage speech providers… → Speech server**, enter an HTTPS endpoint, choose or enter a speech model ID and voice ID, then enter an API key/bearer token if needed, **Test provider voice**, and **Use provider**. **Refresh models** is optional; enter the model manually when discovery is unavailable. The provider must support the [OpenAI-compatible speech request](https://developers.openai.com/api/reference/resources/audio/subresources/speech/methods/create) at `/v1/audio/speech` with WAV output. Model discovery can also list chat models, so select a speech-capable model. Plain HTTP is allowed only to a loopback address (127.0.0.1, ::1, localhost), and only when the listener belongs to your user account, or nothing is sent; that check says nothing about where the server sends the text.

The speech server receives the text being read and can incur provider charges; the popup names it with its address, and it may pass the text on to other services (for example a cloud model); Screen Narrator cannot check this. Requests occur after ▶ Start or Test voice. Tokens remain in reader memory unless **Remember token on this device** is selected. Saved tokens are owner-only plaintext at `~/.config/kindle-reader/speech-credentials.json`, bound to the configured endpoint; they are not included in status responses, shell.json or process arguments. Clear token removes the stored token. Closing the popup leaves narration running; Stop cancels speech requests and playback.

## Check for Kokoro model updates

Stop reading, then open **Add / manage speech providers… → Kokoro → Advanced · files & maintenance**. Choose the language
and press **Check for model updates**. If an update is available, use
**Update selected Kokoro model**. Downloads show progress and can be cancelled.
The old model remains selected until both new files pass checksum and speech
validation. Checking never installs an update automatically.

# Speech recognition and public prompts

Open **ElevenLabs → Configuration → Settings → Speech**. Use **Import** to refresh models, voices and pronunciation dictionaries. The provider key needs permission for each operation. Audio processing consumes credits.

## Recordings

Select **ElevenLabs** for transcription. Enable automatic transcription only if your recording policy allows sending audio to ElevenLabs. A manual **Transcribe** also queues the recording. The Connect transcription worker uses the recording's storage provider. No OpenAI key is needed for recognition. When configured, OpenAI summarizes sufficiently long transcripts separately.

Choose Scribe v2 or v3 according to the account. There are also selections for v2 Medical and legacy v1. A selection does not grant account access. Leave the primary language empty for detection. Scribe v3 can take additional languages with a primary code. Choose speaker identification and maximum speakers (0 means automatic), time codes and sound tags. Extra key terms incur additional charges. Enter one phrase per line. Word and character detail is available to administrators under **Details**.

For **Check provider**, look up the recording in the correct workspace. After verifying the customer and recording, enter its transcript ID and choose **Fetch verified transcript**. Clear an unresolved submission only if the provider confirms the request was never processed. A later **Transcribe** can then incur a new charge. If only the summary failed, correct the OpenAI setup and click **Transcribe** again to reuse the existing text.

## IVR and voicemail

These MP3 files are public. Keep personal information, recorded calls and internal scripts out of prompts. Select a default voice and optionally a synthesis model, a supported two-letter language and up to three dictionaries. Multilingual v2 determines its own language. Settings for agent speech are independent.

With the Twilio bridge installed, editing a greeting queues synthesis. After changing the voice or dictionary, choose **Regenerate Twilio prompts** to queue changed files. The scheduled job streams audio into bounded MP3 files. Until a file is ready, Twilio reads the text using its normal fallback. Check **Configuration → IVR prompts**. An interrupted submission stays on hold until you verify the provider's speech history and confirm another charge.

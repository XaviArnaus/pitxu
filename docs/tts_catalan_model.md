# Catalan voice

Catalan uses the multi-speaker model of Projecte Aina (BSC), a VITS trained with Coqui TTS on 487 hours of Festcat, OpenSLR69
and Common Voice. It sounds far less robotic than the Piper ones for Catalan (`ca_ES-upc_*`), which are still in
`storage/tts_models` as a fallback.

- Model: https://huggingface.co/projecte-aina/tts-ca-coqui-vits-multispeaker
- Licence: GPL-3.0.
- 16 kHz, 840 speakers, 47 of them with a name (`ona`, `pau`, `mar`, `bet`, `eli`, `eva`, `caf_*`, `cam_*`...).

## Configuration

One model for both genders, with the speaker chosen per gender (`config/speech.yaml`):

```yaml
text-to-speech:
  per_language:
    ca:
      male: vits_ca
      male_speaker: pau
      female: vits_ca
      female_speaker: mar
```

`male_speaker` / `female_speaker` is the name in the `speaker_id_map` of `vits_ca.onnx.json`. The key is optional and works for any
multi-speaker model (Spanish uses it for `es_ES-sharvard-medium`). Without it Piper uses the first speaker of the model.

## Installing it

The model comes as a Coqui export, not as a Piper one. It has the same inputs as a Piper ONNX, but not the `.onnx.json`.

`vits_ca.onnx` is **not in git** (139 MB, GitHub refuses files over 100 MB, and it is in `.gitignore`), so every machine downloads it.
`vits_ca.onnx.json` is in git: if it is already there, only step 1 is needed, for `vits_ca.onnx`.

1. From the `model/` folder of the repository above, download `vits_ca.onnx` and `speakers.pth` into `storage/tts_models/`.
2. Build the JSON, from the folder of the project:

   ```bash
   python3 bin/make_piper_json_from_coqui
   ```

3. Delete `speakers.pth`: it is only read by that script.

## Things worth knowing

- **The vocabulary layout matters.** Coqui numbers the symbols as `[pad] + punctuations + graphemes + phonemes (not sorted) + [blank]`. Sorting
  them, or putting the blank first, gives intelligible-looking audio that is pure babble. `bin/make_piper_json_from_coqui` has the right one.
- **No BOS/EOS.** The model was trained without them. The script maps Piper's BOS and padding to the blank, and its EOS to nothing.
- **The authors recommend their own fork of espeak-ng** for the phonemes. Piper uses the stock one and it works, but some words could
  be phonemised slightly different than in the training.
- Piper logs `Missing phoneme from id map` if espeak outputs a phoneme that the model does not know.
- To compare other speakers, render the same sentence with several `speaker_id`s through `PiperVoice.synthesize_wav(...,
  syn_config=SynthesisConfig(speaker_id=N))` and listen. The `caf_*` ones look female and the `cam_*` ones male (a guess, from Festcat).

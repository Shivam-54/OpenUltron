"""Ultron's voice: quick to start, without redoing what it says often."""

import numpy as np
import pytest

from ultron import ultron_voice as v

SR = 24000


def test_trim_leaves_a_breath_around_the_words():
    words = np.full(SR, 0.5, np.float32)
    quiet = np.zeros(SR // 2, np.float32)
    out = v.trim(np.concatenate([quiet, words, quiet]), SR)
    assert len(out) / SR == pytest.approx(1.23, abs=0.01)
    assert len(v.trim(quiet, SR)) == len(quiet)  # nothing said: nothing to cut


def test_only_short_lines_are_kept(monkeypatch):
    made = []

    def synth(text, voice, persona="ultron"):
        made.append(text)
        return np.zeros(4, np.float32), SR

    monkeypatch.setattr(v, "_synth", synth)
    v._short.cache_clear()
    for text in ("Done.", "Done.", "long " * 20, "long " * 20):
        v.synth(text)
    v._short.cache_clear()
    assert made == ["Done.", "long " * 20, "long " * 20]


def test_gujarati_detection_and_voice_routing():
    assert v.is_gujarati("હા, હું ગુજરાતીમાં વાત કરી શકું છું!")
    assert v.is_gujarati("Wi-Fi ચાલુ છે.")
    assert not v.is_gujarati("नमस्ते सर")
    assert not v.is_gujarati("Wi-Fi is on.")

    assert v._select_voice("હા, હું ગુજરાતીમાં વાત કરી શકું છું!", None, v.VOICE) == v.GUJARATI_VOICE
    assert v._select_voice("नमस्ते सर", None, v.VOICE) == v.HINDI_VOICE
    assert v._select_voice("Wi-Fi is on.", None, v.VOICE) == v.VOICE
    assert v._select_voice("Wi-Fi is on.", "en-GB-RyanNeural", v.VOICE) == "en-GB-RyanNeural"
    assert v._select_voice("Wi-Fi is on.", None, v.VISION_VOICE) == v.VISION_VOICE

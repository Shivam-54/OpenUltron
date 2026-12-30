"""Find words on a screenshot with Windows' own OCR (nothing leaves the PC)."""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

_SCRIPT = Path(__file__).with_name("ocr.ps1")
_MAX_SIDE = 10000  # OcrEngine.MaxImageDimension
# Words that describe the kind of thing, not what is written on it.
_KIND = re.compile(
    r"^(the|a|an) | (button|link|tab|menu|menu item|text|label|option|word|icon)$", re.I
)
# The words for it in the languages Ultron speaks; OCR may drop the cedilla.
_SECRET = re.compile(
    r"\b(password|passcode|pass code|pin|cvv|cvc|parola\w*|[sş]ifre\w*|senha)\b|पासवर्ड",
    re.I,
)


def ocr(img: Any, scale: int = 2) -> list[list[list]] | None:
    """Lines of [word, x, y, width, height] in *img* pixels; None if OCR can't run."""
    # small UI text reads better enlarged
    scale = max(1, min(scale, _MAX_SIDE // max(img.width, img.height)))
    with tempfile.TemporaryDirectory() as tmp:
        path = os.path.join(tmp, "screen.png")
        img.resize((img.width * scale, img.height * scale)).save(path)
        if sys.platform == "darwin":
            return _ocr_vision(path, scale)
        if sys.platform != "win32":
            return None
        try:
            r = subprocess.run(
                ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File"]
                + [str(_SCRIPT), path],
                capture_output=True,
                text=True,
                encoding="utf-8",
                timeout=30,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            )
        except (OSError, subprocess.TimeoutExpired):
            return None
    if r.returncode:
        return None
    lines = []
    for raw in (r.stdout or "").splitlines():
        if not raw.startswith("["):
            continue
        words = json.loads(raw)
        if words and isinstance(words[0], str):  # a one-word line isn't nested
            words = [words]
        lines.append(
            [
                [t, x / scale, y / scale, bw / scale, bh / scale]
                for t, x, y, bw, bh in words
            ]
        )
    return lines


def _ocr_vision(path: str, scale: int) -> list[list[list]] | None:
    """Use the system Vision framework via Swift; no Python Vision package needed."""
    swift = r'''
import Foundation
import ImageIO
import Vision
let url = URL(fileURLWithPath: CommandLine.arguments[1])
guard let source = CGImageSourceCreateWithURL(url as CFURL, nil),
      let image = CGImageSourceCreateImageAtIndex(source, 0, nil) else { exit(2) }
let request = VNRecognizeTextRequest()
request.recognitionLevel = .accurate
request.usesLanguageCorrection = false
do {
    try VNImageRequestHandler(cgImage: image).perform([request])
    let width = Double(image.width), height = Double(image.height)
    let lines: [[[Any]]] = (request.results ?? []).compactMap { observation in
        guard let text = observation.topCandidates(1).first?.string else { return nil }
        let box = observation.boundingBox
        let words = text.split(whereSeparator: { $0.isWhitespace })
        let units = max(1, words.reduce(0) { $0 + $1.count } + max(0, words.count - 1))
        var offset = 0
        return words.map { word in
            let start = Double(offset) / Double(units)
            offset += word.count
            let end = Double(offset) / Double(units)
            offset += 1
            return [String(word), (box.minX + box.width * start) * width,
                    (1 - box.maxY) * height, box.width * (end - start) * width,
                    box.height * height]
        }
    }
    let data = try JSONSerialization.data(withJSONObject: lines)
    print(String(data: data, encoding: .utf8) ?? "[]")
} catch { exit(3) }
'''
    with tempfile.TemporaryDirectory() as tmp:
        script = os.path.join(tmp, "vision_ocr.swift")
        try:
            Path(script).write_text(swift, encoding="utf-8")
            result = subprocess.run(
                ["/usr/bin/swift", "-module-cache-path", os.path.join(tmp, "module-cache"), script, path], capture_output=True, text=True,
                encoding="utf-8", timeout=45, check=False,
            )
            if result.returncode:
                return None
            raw = json.loads(result.stdout)
            return [
                [
                    [str(text), x / scale, y / scale, w / scale, h / scale]
                    for text, x, y, w, h in line
                ]
                for line in raw
                if line
            ]
        except (OSError, subprocess.SubprocessError, ValueError, TypeError):
            return None


def _plain(text: str) -> str:
    return re.sub(r"[^\w]+", " ", text).strip().casefold()


def find(lines: list[list[list]], target: str) -> list[tuple[int, int, str]]:
    """Every place the target's words are written: (x, y of the middle, whole line)."""
    want = target.strip().strip("\"'“”")
    while (cut := _KIND.sub("", want)) != want:
        want = cut
    want = _plain(want)
    hits = []
    for words in lines if want else []:
        for i in range(len(words)):
            for j in range(i + 1, len(words) + 1):
                if _plain(" ".join(w[0] for w in words[i:j])) != want:
                    continue
                left, right = words[i][1], words[j - 1][1] + words[j - 1][3]
                top = min(w[2] for w in words[i:j])
                bottom = max(w[2] + w[4] for w in words[i:j])
                line = " ".join(w[0] for w in words)
                hits.append(
                    (round((left + right) / 2), round((top + bottom) / 2), line)
                )
    return hits


def asks_for_secret(lines: list[list[list]]) -> bool:
    """A password, PIN or card-code label is written there."""
    return any(_SECRET.search(" ".join(w[0] for w in words)) for words in lines)

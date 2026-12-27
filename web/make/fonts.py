"""Cut the two typefaces down to what a Korean name and our words need (all 2,350 syllables of KS X 1001).

Run: <python with fontTools and brotli> web/make/fonts.py <NotoSansKR.ttf> <DoHyeon-Regular.ttf>
Writes web/kit/fonts/*.woff2. The licence of both (SIL OFL 1.1) lies beside them.
"""
import subprocess, sys, tempfile
from pathlib import Path

OUT = Path(__file__).resolve().parent.parent / "kit" / "fonts"
SYLLABLES = "".join(bytes([a, b]).decode("euc-kr") for a in range(0xB0, 0xC9) for b in range(0xA1, 0xFF))
CHARS = "".join(map(chr, range(32, 127))) + SYLLABLES + "ㄱㄴㄷㄹㅁㅂㅅㅇㅈㅊㅋㅌㅍㅎ·…–—‘’“”→←↑↓✓×○●"


def run(*args): subprocess.run([sys.executable, "-m", *map(str, args)], check=True, capture_output=True)


with tempfile.TemporaryDirectory() as tmp:
    tmp = Path(tmp)
    (tmp / "chars.txt").write_text(CHARS, encoding="utf-8")
    run("fontTools.varLib.instancer", sys.argv[1], "wght=500:800", "-o", tmp / "text.ttf")
    for source, name in ((tmp / "text.ttf", "text"), (sys.argv[2], "sign")):
        run("fontTools.subset", source, f"--text-file={tmp / 'chars.txt'}", "--flavor=woff2",
            f"--output-file={OUT / (name + '.woff2')}", "--layout-features=kern", "--no-hinting", "--desubroutinize")
        print(name, (OUT / (name + ".woff2")).stat().st_size)

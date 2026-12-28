"""Somebody else's speech program: ``speech.py --say IN --to OUT`` or ``speech.py --hear AUDIO`` (H517)."""
import sys
import wave

if sys.argv[1] == "--say":
    with open(sys.argv[2], encoding="utf-8") as told:
        text = told.read()
    with wave.open(sys.argv[4], "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(8000)
        out.writeframes(b"\0\0" * (100 + len(text)))
else:
    with open(sys.argv[2], "rb") as sound:
        print("heard", len(sound.read()), "bytes elsewhere")

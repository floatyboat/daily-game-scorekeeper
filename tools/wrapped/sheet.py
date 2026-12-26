"""Decks side by side in one image to look over, a row of five cards at a time:

    python3 tools/wrapped/sheet.py <png to write> <folder under reports/wrapped/out> ...
"""
import os
import sys

from PIL import Image

from paths import OUT

W, H, GAP = 540, 675, 10
decks = []
for folder in sys.argv[2:]:
    root = os.path.join(OUT, folder)
    cards = [os.path.join(root, n) for n in sorted(os.listdir(root)) if n.endswith('.png')]
    decks += [cards[i:i + 5] for i in range(0, len(cards), 5)]
sheet = Image.new('RGB', (5 * (W + GAP) - GAP, len(decks) * (H + GAP) - GAP), '#282828')
for y, row in enumerate(decks):
    for x, path in enumerate(row):
        sheet.paste(Image.open(path).resize((W, H)), (x * (W + GAP), y * (H + GAP)))
sheet.save(sys.argv[1])

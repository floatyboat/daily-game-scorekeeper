"""Where the tool keeps what it pulls, draws and sends: reports/wrapped at the
repository root, which git ignores, because everything in it carries real names."""
import os

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SRC = os.path.join(REPO, 'src')
WORK = os.path.join(REPO, 'reports', 'wrapped')
DATA = os.path.join(WORK, 'data')            # one file per server, from pull.py
OUT = os.path.join(WORK, 'out')              # the decks cards.py draws
SNAP = os.path.join(WORK, 'bin', 'snap')     # the HTML-to-PNG tool snap/build.sh builds

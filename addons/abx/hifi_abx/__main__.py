import sys

from .server import restore, serve

sys.exit(restore() if sys.argv[1:] == ["--restore"] else serve())

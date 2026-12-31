__version__ = "0.4.2"

import os

# Speech recognition and translation share work between threads. By default a thread that has
# finished its part keeps a core busy while it waits for the others; when the computer has other
# work, that made both five to ten times slower. Read once, when the library is loaded.
os.environ.setdefault("OMP_WAIT_POLICY", "PASSIVE")

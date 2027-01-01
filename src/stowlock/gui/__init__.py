import os

if os.name == "nt":
    # GTK draws with the processor here, as its ways over the graphics card show black borders or crash on
    # some computers. It finds that out only after trying them, which takes more than half a second.
    os.environ.setdefault("GSK_RENDERER", "cairo")

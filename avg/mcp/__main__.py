"""`python -m avg.mcp ...` is the same as `avg-server mcp ...`."""

import sys

from avg.mcp.cli import main

raise SystemExit(main(sys.argv[1:]))

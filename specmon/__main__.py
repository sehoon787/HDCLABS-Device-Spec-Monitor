"""`python -m specmon` 진입점. 담당: cli.main 호출만."""
import sys

from specmon.cli import main

sys.exit(main())

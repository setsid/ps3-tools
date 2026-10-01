#!/usr/bin/env python3
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from ps3tools import crashreport

crashreport.install()

from ps3tools.shell.app import main

if __name__ == "__main__":
    crashreport.note("Application started")
    sys.exit(main())

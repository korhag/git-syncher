#!/usr/bin/env python3
"""Git askpass for GitHub HTTPS. Only stdout goes to Git."""
import getpass
import re
import sys
import warnings

if __name__ == "__main__":
    warnings.simplefilter("error", getpass.GetPassWarning)
    prompt = sys.argv[1]
    try:
        if not re.fullmatch(r"(Username|Password) for 'https://(?:[A-Za-z0-9_-]+@)?github[.]com(?:/[^']*)?': *", prompt):
            sys.exit("Expected a GitHub HTTPS prompt.")
        with open("/dev/tty", "w") as tty:
            if prompt.startswith("Username for "):
                tty.write("GitHub username > ")
                tty.flush()
                with open("/dev/tty") as reader:
                    value = reader.readline().strip()
                if not re.fullmatch(r"[A-Za-z0-9_-]+", value):
                    sys.exit("Invalid GitHub username.")
            elif prompt.startswith("Password for "):
                value = getpass.getpass("GitHub personal access token (PAT, hidden) > ", stream=tty).strip()
                if not value:
                    sys.exit(1)
            else:
                sys.exit("Unrecognized Git prompt.")
            print(value)
    except (OSError, EOFError, KeyboardInterrupt, getpass.GetPassWarning):
        sys.exit("GitHub sign-in cancelled. Use an interactive terminal.")

"""Compatibility entry point for the installed MXU clients."""
import os

from agent.ai.worker import main


if __name__ == "__main__":
    # The frontend keeps stdin open for cancellation until the worker exits.
    os._exit(main())

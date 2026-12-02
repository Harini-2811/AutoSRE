"""AutoSRE AI Investigation Engine.

Receives incident reports (JSON) from the Monitoring component, analyses them
with a fine-tuned Qwen model, and produces recovery proposals (JSON) for the
Recovery Engine. It never executes anything itself.
"""

__version__ = "0.1.0"

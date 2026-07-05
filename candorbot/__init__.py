"""Candor Bot — transparent, obfuscation-resistant Discord moderation.

Design principles:
  * Every decision returns a trace — an auditable explanation, stored as JSON.
  * Fail loud. No silent fallbacks, no swallowed exceptions; failures are logged.
  * Detain, don't ban. The bot slows things down and surfaces them; the heavy
    calls stay a human's.
"""

__version__ = "0.1.0"

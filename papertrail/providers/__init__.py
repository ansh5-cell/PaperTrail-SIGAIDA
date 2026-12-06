"""The answer providers /ask can use.

Each provider is one module with the same five names:

    NAME               "anthropic"; what a request names in its X-Provider header
    LABEL              "Claude"; what error sentences call it
    server_key()       the server's own key for it, "" if there is none
    key_looks_valid()  whether a visitor's key has this provider's shape
    complete(system, prompt, api_key=None) -> Completion

To add a provider, write one such module and list it in PROVIDERS. The prompt, the citation
handling and the response shape live in papertrail/answer.py and are the same for all of them.
"""

from papertrail.providers import anthropic, openai
from papertrail.providers.base import AnswerError, Completion

PROVIDERS = {module.NAME: module for module in (anthropic, openai)}

__all__ = ["PROVIDERS", "AnswerError", "Completion"]

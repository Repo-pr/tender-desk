"""The model-facing pipeline.

Imports from both `core` and `adapters`. The dependency runs one way only:
`core` knows about neither, which is what keeps the decision logic testable
with no keys and the measured runs reproducible.
"""

from .extract import Extraction, extract
from .discover import Draft, draft, tight_scope

__all__ = ["Extraction", "extract", "Draft", "draft", "tight_scope"]

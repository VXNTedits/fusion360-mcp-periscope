"""PERISCOPE bridge: threading, HTTP and lifecycle. Zero Fusion domain logic.

Layer boundary, deliberately: this package knows how to get a request onto
Fusion's main thread and a JSON response back out. What that request *means* is
entirely the extractor's business.
"""

__version__ = "1.1.0"

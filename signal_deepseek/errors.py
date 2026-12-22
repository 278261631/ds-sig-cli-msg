"""Domain errors whose messages are safe to show to the local user."""


class BridgeError(Exception):
    """Base class for expected, user-facing failures."""


class ConfigError(BridgeError):
    """The local configuration is missing or invalid."""


class RuntimeNotReady(BridgeError):
    """The bundled Java / signal-cli runtime is unavailable."""


class DeepSeekError(BridgeError):
    """The DeepSeek API request failed or returned an unusable answer."""


class SignalError(BridgeError):
    """Sending or receiving through signal-cli failed."""


class SignalRpcError(SignalError):
    """signal-cli returned a JSON-RPC error or a failed delivery result."""

    def __init__(self, message: str, code: object = None):
        super().__init__(message)
        self.code = code


class SignalStreamError(SignalError):
    """The signal-cli event stream could not be read."""

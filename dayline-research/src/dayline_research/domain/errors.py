"""Explicit failure boundaries; no adapter may silently return fake success."""


class ResearchError(Exception):
    """Base error for research workflows."""


class NotImplementedStage(ResearchError, NotImplementedError):
    """A planned component is not implemented in the architecture scaffold."""


class ConfigurationIncomplete(ResearchError):
    """Required configuration is absent or ambiguous."""


class DataNotReady(ResearchError):
    """The target trading session does not have qualifying price data."""


class QualityGateFailed(ResearchError):
    """Evidence cannot be published under the configured data policy."""


class ProviderUnavailable(ResearchError):
    """An optional text provider could not produce attributable evidence."""


class RevisionConflict(ResearchError):
    """Persisted state changed since the caller read its revision."""

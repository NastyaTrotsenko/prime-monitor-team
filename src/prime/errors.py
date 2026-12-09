class PrimeMonitorError(Exception):
    """Base error suitable for a concise, secret-safe CLI message."""


class ConfigurationError(PrimeMonitorError):
    pass


class SourceConfigurationError(PrimeMonitorError):
    pass


class DataSourceError(PrimeMonitorError):
    pass

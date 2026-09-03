import os

from dotenv import load_dotenv


# Copy variables from the local .env file into os.environ. Existing variables
# take priority, which is useful when a deployment platform supplies secrets.
load_dotenv(override=False)

# The keys are the names used by the Python files in this project. The values
# are the corresponding names in .env. Most are identical, but VERIFY_TOKEN is
# exposed by this module under a shorter name for compatibility with old code.
_ENVIRONMENT_VARIABLES = {
    'STRAVA_CLIENT_ID': 'STRAVA_CLIENT_ID',
    'STRAVA_CLIENT_SECRET': 'STRAVA_CLIENT_SECRET',
    'VERIFY_TOKEN': 'STRAVA_VERIFY_TOKEN',
    'AUTH_CODE': 'AUTH_CODE',
    'ACCESS_TOKEN': 'ACCESS_TOKEN',
    'REFRESH_TOKEN': 'REFRESH_TOKEN',
}

# This documents which names config.py intentionally makes available when code
# uses an import such as `from config import REFRESH_TOKEN`.
__all__ = list(_ENVIRONMENT_VARIABLES)


def __getattr__(name):
    """Load a configuration value the first time another module requests it."""
    # Python calls this function only when `name` has not already been defined
    # in this module. This lets each script load only the settings it imports.
    environment_name = _ENVIRONMENT_VARIABLES.get(name)
    if environment_name is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")

    value = os.getenv(environment_name)
    if not value:
        # Mention the variable's name, but never include its secret value.
        raise RuntimeError(
            f'Required environment variable {environment_name} is not set.'
        )

    # Save the value as a normal module variable. Future requests can then use
    # it directly instead of calling this function and reading the environment.
    globals()[name] = value
    return value

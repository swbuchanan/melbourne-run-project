# Python 3.12 to match .python-version, so uv uses this interpreter instead of
# downloading one.
FROM mcr.microsoft.com/devcontainers/python:3.12

# The devcontainer image does not ship uv, and postCreateCommand runs
# `uv sync`. Copy in Astral's static binaries, pinned so every rebuild gets the
# same uv; bump the tag deliberately.
COPY --from=ghcr.io/astral-sh/uv:0.13.10 /uv /uvx /usr/local/bin/

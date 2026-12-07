#!/usr/bin/env bash
# Лаунчер диктофона: завжди з venv-пітоном (там mypy для type-gate).
cd "$(dirname "$(readlink -f "$0")")" || exit 1
exec .venv/bin/python dictaphone.py "$@"

#!/bin/sh
# Install: printf '#!/bin/sh\nexec sh scripts/pre-commit.sh\n' > .git/hooks/pre-commit && chmod +x .git/hooks/pre-commit
cd "$(git rev-parse --show-toplevel)" || exit 1
# git exports these for the hook; tests must not see them
unset GIT_DIR GIT_INDEX_FILE GIT_WORK_TREE

py=.venv/bin/python
if [ ! -x "$py" ]; then
    echo "pre-commit: no .venv, run: uv sync --extra dev --group test" >&2
    exit 1
fi

"$py" -m ruff check . && "$py" -m mypy && "$py" -m pytest -q -W error -n 2

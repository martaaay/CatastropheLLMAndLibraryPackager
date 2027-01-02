"""Per-machine choices for optional Ubuntu components."""
import json
import os
from pathlib import Path
import stat
import tempfile

from . import paths


class ComponentError(ValueError):
    """The requested component selection cannot be safely read or saved."""


def validate(data: object) -> dict[str, bool]:
    defaults = {"coding": True, "terminal": True, "desktop": True}
    if not isinstance(data, dict) or data.keys() - defaults.keys():
        raise ComponentError("components.json must contain only coding, terminal and desktop choices")
    if not all(isinstance(value, bool) for value in data.values()):
        raise ComponentError("components.json choices must be true or false")
    return defaults | data


def _unique_keys(pairs):
    result = dict(pairs)
    if len(result) != len(pairs):
        raise ComponentError("Duplicate key in components.json")
    return result


def load() -> dict[str, bool]:
    path = Path(paths.STATE, "components.json")
    try:
        try:
            mode = path.lstat().st_mode
        except FileNotFoundError:
            return validate({})
        if not stat.S_ISREG(mode):
            raise ComponentError(f"{path} must be a regular file")
        data = json.loads(path.read_text(encoding="utf-8"), object_pairs_hook=_unique_keys)
    except ComponentError:
        raise
    except (OSError, ValueError, RecursionError) as exc:
        raise ComponentError(f"Cannot read {path}; check permissions and JSON format") from exc
    return validate(data)


def save(data: object) -> None:
    selection = validate(data)
    path = Path(paths.STATE, "components.json")
    temporary = None
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         prefix=".components.json.", delete=False) as out:
            temporary = Path(out.name)
            json.dump(selection, out)
            out.write("\n")
        os.replace(temporary, path)
        temporary = None
    except OSError as exc:
        raise ComponentError(f"Cannot save {path}; check state directory permissions") from exc
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)

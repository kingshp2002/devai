"""Static Django project intelligence.

Everything here is read-only and *static*: the project's ``manage.py`` is never
imported, no settings module is executed and no database is opened.  The profile
is built from the AST of ``settings.py``, the app layout and the local import
graph, so it is cheap enough to run before every coding task and safe on a
project whose dependencies are only partly installed.
"""

from __future__ import annotations

import ast
import re
from dataclasses import asdict, dataclass, field
from pathlib import Path

from devai.project.imports import build_import_graph
from devai.quality.checks import python_definitions

_SKIP_DIRS = {".venv", "venv", "node_modules", "__pycache__", ".git", ".mypy_cache"}
_SETTINGS_RE = re.compile(
    r"""DJANGO_SETTINGS_MODULE["']?\s*,\s*["'](?P<module>[\w.]+)["']"""
)


@dataclass(slots=True)
class DjangoApp:
    """One INSTALLED_APPS entry that lives inside this project."""

    name: str
    path: str
    models: list[str] = field(default_factory=list)
    views: list[str] = field(default_factory=list)
    serializers: list[str] = field(default_factory=list)
    urls: list[str] = field(default_factory=list)
    permissions: list[str] = field(default_factory=list)
    migration_dir: str = ""
    migrations: list[str] = field(default_factory=list)

    @property
    def model_files(self) -> list[str]:
        base = f"{self.path}/models.py" if self.path else "models.py"
        return [base]

    def to_dict(self) -> dict[str, object]:
        return asdict(self)


@dataclass(slots=True)
class DjangoProfile:
    """A compact dependency map of one Django project."""

    root: str
    is_django: bool = False
    settings_module: str = ""
    settings_file: str = ""
    installed_apps: list[str] = field(default_factory=list)
    apps: list[DjangoApp] = field(default_factory=list)
    middleware: list[str] = field(default_factory=list)
    databases: dict[str, str] = field(default_factory=dict)
    auth_user_model: str = ""
    migration_dirs: list[str] = field(default_factory=list)
    dependency_map: dict[str, list[str]] = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)

    def app_for_path(self, rel: str) -> DjangoApp | None:
        """The app that owns ``rel``; the longest matching app path wins."""
        best: DjangoApp | None = None
        for app in self.apps:
            prefix = f"{app.path}/" if app.path else ""
            if not prefix or rel.startswith(prefix):
                if best is None or len(app.path) > len(best.path):
                    best = app
        return best

    @property
    def models_files(self) -> list[str]:
        found: list[str] = []
        for app in self.apps:
            for rel in app.model_files:
                if (Path(self.root) / rel).is_file() and rel not in found:
                    found.append(rel)
        return found

    def summary(self) -> str:
        if not self.is_django:
            return "not a Django project"
        apps = ", ".join(app.name for app in self.apps[:8]) or "none found"
        return (
            f"Django project: settings={self.settings_module or '?'}, "
            f"{len(self.installed_apps)} installed app(s), local apps: {apps}"
        )

    def to_dict(self) -> dict[str, object]:
        data = asdict(self)
        data["apps"] = [app.to_dict() for app in self.apps]
        return data


# ------------------------------------------------------------------ parsing ---
def _assignment_source(tree: ast.Module, name: str) -> ast.AST | None:
    for node in tree.body:
        if isinstance(node, ast.Assign):
            if any(isinstance(target, ast.Name) and target.id == name for target in node.targets):
                return node.value
        elif (
            isinstance(node, ast.AnnAssign)
            and isinstance(node.target, ast.Name)
            and node.target.id == name
        ):
            return node.value
    return None


def _literal(tree: ast.Module, name: str) -> object | None:
    value = _assignment_source(tree, name)
    if value is None:
        return None
    try:
        return ast.literal_eval(value)
    except (ValueError, SyntaxError):
        return None


def _strings(value: object) -> list[str]:
    if isinstance(value, (list, tuple)):
        return [str(item) for item in value if isinstance(item, str)]
    return []


def _dotted_names(node: ast.AST | None) -> list[str]:
    """Names in a middleware/tuple expression, even with non-literal entries."""
    if node is None:
        return []
    names: list[str] = []
    for child in ast.walk(node):
        if isinstance(child, ast.Attribute):
            names.append(_dotted(child))
        elif isinstance(child, ast.Name):
            names.append(child.id)
    return names


def _dotted(node: ast.AST) -> str:
    parts: list[str] = []
    while isinstance(node, ast.Attribute):
        parts.append(node.attr)
        node = node.value
    if isinstance(node, ast.Name):
        parts.append(node.id)
    return ".".join(reversed(parts))


def _settings_candidates(root: Path, module: str) -> list[Path]:
    if not module:
        return []
    rel = module.replace(".", "/")
    return [root / f"{rel}.py", root / rel / "__init__.py"]


def _find_settings_module(root: Path) -> str:
    manage = root / "manage.py"
    if manage.is_file():
        try:
            match = _SETTINGS_RE.search(manage.read_text(encoding="utf-8", errors="replace"))
        except OSError:
            match = None
        if match:
            return match.group("module")
    for candidate in ("config/settings.py", "settings.py", "mysite/settings.py"):
        if (root / candidate).is_file():
            return candidate[: -len(".py")].replace("/", ".")
    return ""


def _app_files(root: Path, app_path: str) -> dict[str, str]:
    """``{'models': 'shop/models.py', ...}`` for an app directory."""
    base = root / app_path
    found: dict[str, str] = {}
    for kind in ("models", "views", "serializers", "urls", "admin", "tests"):
        single = base / f"{kind}.py"
        package = base / kind
        if single.is_file():
            found[kind] = f"{app_path}/{kind}.py" if app_path else f"{kind}.py"
        elif (package / "__init__.py").is_file():
            found[kind] = f"{app_path}/{kind}/__init__.py" if app_path else f"{kind}/__init__.py"
    return found


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _definition_names(text: str, *, kinds: set[str] | None = None) -> list[str]:
    return [
        definition.name
        for definition in python_definitions(text)
        if kinds is None or definition.kind in kinds
    ]


def _serializer_names(text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    names: list[str] = []
    for node in tree.body:
        if not isinstance(node, ast.ClassDef):
            continue
        bases = {_dotted(base) for base in node.bases}
        if any(
            base.endswith(("Serializer", "ModelSerializer", "SerializerMixin"))
            for base in bases
        ):
            names.append(node.name)
    return names


def _url_patterns(text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    patterns: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        name = _dotted(node.func)
        if name.rsplit(".", 1)[-1] not in {"path", "re_path", "url"}:
            continue
        if node.args and isinstance(node.args[0], ast.Constant) and isinstance(
            node.args[0].value, str
        ):
            patterns.append(node.args[0].value)
    return patterns


def _permission_names(text: str) -> list[str]:
    try:
        tree = ast.parse(text)
    except SyntaxError:
        return []
    found: list[str] = []
    for node in ast.walk(tree):
        target: ast.AST | None = None
        if isinstance(node, ast.Assign):
            if any(
                isinstance(item, ast.Name) and item.id == "permission_classes"
                for item in node.targets
            ):
                target = node.value
        elif isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            if node.target.id == "permission_classes":
                target = node.value
        if target is not None:
            for name in _dotted_names(target):
                if name not in found:
                    found.append(name)
    return found


def _databases(node: ast.AST | None) -> dict[str, str]:
    """alias -> ENGINE from a DATABASES dict, even when values are expressions."""
    if not isinstance(node, ast.Dict):
        return {}
    found: dict[str, str] = {}
    for key, value in zip(node.keys, node.values, strict=False):
        if not isinstance(key, ast.Constant) or not isinstance(key.value, str):
            continue
        if not isinstance(value, ast.Dict):
            continue
        engine = ""
        for inner_key, inner_value in zip(value.keys, value.values, strict=False):
            if (
                isinstance(inner_key, ast.Constant)
                and inner_key.value == "ENGINE"
                and isinstance(inner_value, ast.Constant)
            ):
                engine = str(inner_value.value)
        found[key.value] = engine
    return found


def _migrations(root: Path, app_path: str) -> tuple[str, list[str]]:
    directory = root / app_path / "migrations"
    if not directory.is_dir():
        return "", []
    files = sorted(
        path.name
        for path in directory.glob("*.py")
        if path.name != "__init__.py" and not path.name.startswith("_")
    )
    rel = f"{app_path}/migrations" if app_path else "migrations"
    return rel, files


# ------------------------------------------------------------------ profile ---
def detect_django(root: Path | str) -> DjangoProfile:
    """Describe the Django project at ``root`` without importing Django."""
    root = Path(root).resolve()
    profile = DjangoProfile(root=str(root))
    if not (root / "manage.py").is_file():
        profile.warnings.append("no manage.py")
        return profile

    profile.is_django = True
    profile.settings_module = _find_settings_module(root)
    settings_path = next(
        (path for path in _settings_candidates(root, profile.settings_module) if path.is_file()),
        None,
    )
    if settings_path is None:
        profile.warnings.append("settings module not found")
        return profile
    profile.settings_file = settings_path.relative_to(root).as_posix()
    text = _read(settings_path)
    try:
        tree = ast.parse(text)
    except SyntaxError:
        profile.warnings.append("settings.py does not parse")
        return profile

    profile.installed_apps = _strings(_literal(tree, "INSTALLED_APPS"))
    middleware_value = _literal(tree, "MIDDLEWARE")
    profile.middleware = (
        _strings(middleware_value) or _dotted_names(_assignment_source(tree, "MIDDLEWARE"))
    )
    profile.auth_user_model = str(_literal(tree, "AUTH_USER_MODEL") or "")

    profile.databases = _databases(_assignment_source(tree, "DATABASES"))

    local_apps: list[DjangoApp] = []
    for dotted in profile.installed_apps:
        app_path = dotted.replace(".", "/")
        if not (root / app_path).is_dir() or app_path.startswith("."):
            continue
        files = _app_files(root, app_path)
        if not files:
            continue
        app = DjangoApp(name=dotted, path=app_path)
        if "models" in files:
            app.models = _definition_names(_read(root / files["models"]), kinds={"class"})
        if "views" in files:
            views_text = _read(root / files["views"])
            app.views = _definition_names(views_text)
            app.permissions = _permission_names(views_text)
        if "serializers" in files:
            app.serializers = _serializer_names(_read(root / files["serializers"]))
        if "urls" in files:
            app.urls = _url_patterns(_read(root / files["urls"]))
        app.migration_dir, app.migrations = _migrations(root, app_path)
        local_apps.append(app)
        if app.migration_dir:
            profile.migration_dirs.append(app.migration_dir)
    profile.apps = local_apps

    profile.dependency_map = _dependency_map(root, local_apps)
    return profile


def _dependency_map(root: Path, apps: list[DjangoApp]) -> dict[str, list[str]]:
    """Who imports whom between local apps, from the local import graph."""
    by_path = {app.path: app.name for app in apps}
    mapping: dict[str, list[str]] = {app.name: [] for app in apps}
    try:
        graph = build_import_graph(root)
    except Exception:  # the graph is an extra, never a requirement
        return mapping
    for app in apps:
        for source, targets in graph.edges.items():
            if not source.startswith(f"{app.path}/"):
                continue
            for target in targets:
                owner = next(
                    (name for path, name in by_path.items() if target.startswith(f"{path}/")),
                    "",
                )
                if owner and owner != app.name and owner not in mapping[app.name]:
                    mapping[app.name].append(owner)
    return {name: sorted(dependencies) for name, dependencies in mapping.items()}


def apps_for_files(profile: DjangoProfile, files: list[str]) -> list[str]:
    """Apps whose ``models`` module (or package) one of ``files`` belongs to."""
    found: list[str] = []
    for app in profile.apps:
        for rel in files:
            if rel == f"{app.path}/models.py" or rel.startswith(f"{app.path}/models/"):
                if app.name not in found:
                    found.append(app.name)
    return found


def is_django_project(root: Path | str) -> bool:
    return (Path(root) / "manage.py").is_file()

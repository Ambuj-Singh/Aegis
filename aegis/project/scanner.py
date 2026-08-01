from pathlib import Path

from aegis.project.ignore import (
    should_ignore_name,
    should_ignore_suffix,
)
from aegis.project.models import FileInfo, ProjectInfo


LANGUAGE_BY_EXTENSION: dict[str, str] = {
    ".bash": "Shell",
    ".c": "C",
    ".cc": "C++",
    ".cpp": "C++",
    ".cs": "C#",
    ".css": "CSS",
    ".dart": "Dart",
    ".go": "Go",
    ".h": "C/C++ Header",
    ".hpp": "C++ Header",
    ".html": "HTML",
    ".java": "Java",
    ".js": "JavaScript",
    ".json": "JSON",
    ".jsx": "React JSX",
    ".kt": "Kotlin",
    ".kts": "Kotlin Script",
    ".md": "Markdown",
    ".php": "PHP",
    ".py": "Python",
    ".rb": "Ruby",
    ".rs": "Rust",
    ".sh": "Shell",
    ".sql": "SQL",
    ".swift": "Swift",
    ".toml": "TOML",
    ".ts": "TypeScript",
    ".tsx": "React TSX",
    ".xml": "XML",
    ".yaml": "YAML",
    ".yml": "YAML",
}


FRAMEWORK_MARKERS: dict[str, tuple[str, ...]] = {
    "Android": (
        "AndroidManifest.xml",
    ),
    "Docker": (
        "Dockerfile",
        "docker-compose.yml",
        "docker-compose.yaml",
    ),
    "FastAPI/Python": (
        "requirements.txt",
        "pyproject.toml",
    ),
    "Flutter": (
        "pubspec.yaml",
    ),
    "Gradle": (
        "build.gradle",
        "build.gradle.kts",
        "settings.gradle",
        "settings.gradle.kts",
    ),
    "Maven": (
        "pom.xml",
    ),
    "Node.js": (
        "package.json",
    ),
    "React/Vite": (
        "vite.config.js",
        "vite.config.ts",
    ),
    "Rust": (
        "Cargo.toml",
    ),
}


class ProjectScanner:
    def scan(
        self,
        root: str | Path,
    ) -> ProjectInfo:
        project_root = Path(root).expanduser().resolve()

        if not project_root.exists():
            raise FileNotFoundError(
                f"Project path does not exist: {project_root}"
            )

        if not project_root.is_dir():
            raise NotADirectoryError(
                f"Project path is not a directory: {project_root}"
            )

        project = ProjectInfo(
            root=project_root,
            name=project_root.name,
            is_git_repository=(
                project_root / ".git"
            ).is_dir(),
        )

        detected_languages: set[str] = set()
        detected_frameworks: set[str] = set()

        self._scan_directory(
            directory=project_root,
            project=project,
            detected_languages=detected_languages,
            detected_frameworks=detected_frameworks,
        )

        project.languages = sorted(detected_languages)
        project.frameworks = sorted(detected_frameworks)

        return project

    def _scan_directory(
        self,
        directory: Path,
        project: ProjectInfo,
        detected_languages: set[str],
        detected_frameworks: set[str],
    ) -> None:
        try:
            entries = sorted(
                directory.iterdir(),
                key=lambda path: path.name.lower(),
            )
        except PermissionError:
            project.ignored_entries += 1
            return
        except OSError:
            project.ignored_entries += 1
            return

        for entry in entries:
            if should_ignore_name(entry.name):
                project.ignored_entries += 1
                continue

            if entry.is_symlink():
                project.ignored_entries += 1
                continue

            if entry.is_dir():
                project.total_dirs += 1

                self._scan_directory(
                    directory=entry,
                    project=project,
                    detected_languages=detected_languages,
                    detected_frameworks=detected_frameworks,
                )

                continue

            if not entry.is_file():
                project.ignored_entries += 1
                continue

            suffix = entry.suffix.lower()

            if should_ignore_suffix(suffix):
                project.ignored_entries += 1
                continue

            try:
                size_bytes = entry.stat().st_size
            except OSError:
                project.ignored_entries += 1
                continue

            language = LANGUAGE_BY_EXTENSION.get(suffix)

            if language:
                detected_languages.add(language)

            self._detect_frameworks(
                filename=entry.name,
                detected_frameworks=detected_frameworks,
            )

            project.files.append(
                FileInfo(
                    path=entry,
                    relative_path=entry.relative_to(
                        project.root
                    ),
                    extension=suffix,
                    language=language,
                    size_bytes=size_bytes,
                )
            )

            project.total_files += 1
            project.size_bytes += size_bytes

    @staticmethod
    def _detect_frameworks(
        filename: str,
        detected_frameworks: set[str],
    ) -> None:
        for framework, markers in FRAMEWORK_MARKERS.items():
            if filename in markers:
                detected_frameworks.add(framework)

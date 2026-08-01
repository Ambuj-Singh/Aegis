from collections import Counter

from aegis.project.models import ProjectInfo


def format_project_summary(
    project: ProjectInfo,
) -> str:
    language_counts = Counter(
        file.language
        for file in project.files
        if file.language
    )

    lines: list[str] = [
        f"Project     : {project.name}",
        f"Root        : {project.root}",
        (
            "Git         : "
            f"{'Yes' if project.is_git_repository else 'No'}"
        ),
        f"Files       : {project.total_files}",
        f"Directories : {project.total_dirs}",
        f"Ignored     : {project.ignored_entries}",
        f"Size        : {project.size_megabytes} MB",
        "",
        "Languages:",
    ]

    if language_counts:
        for language, count in language_counts.most_common():
            lines.append(
                f"  {language:<18} {count}"
            )
    else:
        lines.append("  Unknown")

    lines.extend(
        [
            "",
            "Frameworks:",
        ]
    )

    if project.frameworks:
        for framework in project.frameworks:
            lines.append(f"  {framework}")
    else:
        lines.append("  Unknown")

    return "\n".join(lines)

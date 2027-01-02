"""Filter styles that are data, see docs/filter-styles.md. The engine makes the filter out of the file."""

from .menu_files import MenuFiles

FILES = MenuFiles("filter-styles", "styles", prefix="style:")
is_style, file_of = FILES.is_one, FILES.file_of

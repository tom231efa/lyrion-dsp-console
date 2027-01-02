"""DSD modulators. Those that are data, see docs/dsd-modulators.md, are at work in the engine; the others belong to sox-dsd."""

from .effect_rules import EFFECTS
from .menu_files import MenuFiles

BUILT_IN = "low-noise"  # the engine has it itself and plays it where a file is missing or refused
SOX_DSD = tuple(EFFECTS["wta_upsampler"]["settings"]["dsd_modulator"]["one_of"])
FILES = MenuFiles("dsd-modulators", "modulators", taken=SOX_DSD)
is_modulator, file_of = FILES.is_one, FILES.file_of

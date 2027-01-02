"""What older versions of the settings meant: an upgraded preset sounds as before."""

from hifi_pipeline.effect_rules import RuleError, read

from .i18n import told, tr

# Wet mix and ambience written by profile versions up to 12. The rooms of those versions were mixed on another scale.
_BRIR_OLD_MIX = (0.70, 0.75)
_BRIR_OLD_AMBIENCE = 0.50


def upgrade_brir_v13(st: dict) -> None:
    """Profile v13: the synthetic rooms were rebuilt so that 1.0 / 1.0 is the natural room. Untouched old defaults
    move there; anything the user dialled in, and every imported WAV, keeps its values."""
    if st.get("room", "reference_room") == "custom":
        # Absent keys meant the old defaults; keep an imported room sounding as before.
        st.setdefault("mix", _BRIR_OLD_MIX[0])
        st.setdefault("ambience", _BRIR_OLD_AMBIENCE)
        return
    mix, amb = st.get("mix", _BRIR_OLD_MIX[0]), st.get("ambience", _BRIR_OLD_AMBIENCE)
    if mix in _BRIR_OLD_MIX and amb == _BRIR_OLD_AMBIENCE:
        st["mix"], st["ambience"] = 1.0, 1.0
    else:
        st.setdefault("mix", _BRIR_OLD_MIX[0])
        st.setdefault("ambience", _BRIR_OLD_AMBIENCE)


def upgrade_preset_v14(pid: str, preset: dict, peq_mode: str = "linear") -> None:
    """Profile v14: the equaliser starts in minimum phase, and one signature preset got a more accurate name. A preset
    that already uses the equaliser keeps the mode it was heard with; so does any name the user chose."""
    st = (preset.get("effects") or {}).get("peq")
    if isinstance(st, dict):
        if st.get("enabled") is True:
            st.setdefault("mode", peq_mode)
        elif st.get("mode", "linear") == "linear":
            st["mode"] = "minimum"
    if pid == "meridian_apodizing" and preset.get("name") == "Meridian · Apodizing 消振铃":
        preset["name"] = "Meridian · Apodizing 无前振铃"


def upgrade_chamber_v15(effects: dict) -> None:
    """Profile v15: the chamber correction of the HD 820 left the OTL card and is a choice of the headphone target now.
    A preset that used it sounds as before."""
    otl = effects.get("otl_hd820")
    if not isinstance(otl, dict):
        return
    pct = otl.pop("chamber_pct", 50.0)
    if isinstance(pct, bool) or not isinstance(pct, (int, float)) or not 0.0 <= pct <= 100.0:
        raise ValueError(tr("otl_hd820.chamber_pct must be a number between 0 and 100"))
    if otl.get("enabled") is not True or pct <= 1e-9:
        return
    target = effects.setdefault("headphone_target", {})
    if not isinstance(target, dict) or not isinstance(target.get("enabled", False), bool):
        raise ValueError(tr("Headphone target curve configuration or enabled flag is invalid"))
    try:
        old = read("headphone_target", target)
    except RuleError as exc:
        raise ValueError(told(exc)) from None
    if otl.get("r_out", 43.0) == 0:  # the card was on for the correction alone
        otl["enabled"] = False
    if target.get("enabled") and old["strength"] > 0:
        return  # the curve of another headphone
    bass = old["bass_db"] if target.get("enabled") else 0.0
    target.update(enabled=True, model="hd820", target="chamber", strength=pct / 100.0, bass_db=bass)

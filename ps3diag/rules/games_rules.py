from ..findings import Finding
from .engine import rule
from .inference import (GAME_FOLDER_NAMES, counted, describe_device,
                        human_bytes, is_are, size_of, split_part, title_rows)

MIN_PLAUSIBLE_PS3_ISO_BYTES = 100 * 1024 ** 2

ISO_FOLDERS = ("PS3ISO", "PS2ISO", "PSXISO", "PSPISO", "BDISO", "DVDISO")


@rule("iso-folders-nested", category="games")
def iso_folders_nested(artefact_set):
    if not artefact_set.collected("games"):
        return None
    findings = []
    for entry in title_rows(artefact_set):
        if entry.get("kind") != "directory":
            continue
        inner = str(entry.get("name") or "").upper()
        outer = str(entry.get("folder") or "").upper()
        if inner not in GAME_FOLDER_NAMES or not outer:
            continue
        findings.append(Finding(
            rule_id="iso-folders-nested",
            severity="error",
            title="One games folder is sitting inside another",
            explanation=(
                f"The {inner} folder is inside the {outer} folder on "
                f"{describe_device(entry.get('device'))}. The console only "
                f"looks in the folders at the very top of a drive, so nothing "
                f"filed inside that one will appear in your games list."),
            fix=(f"Move the {inner} folder out of {outer} so that it sits at "
                 f"the top level of the drive, alongside {outer} instead of "
                 f"inside it."),
            evidence=[f"{entry.get('folder_key')}/{entry.get('name')} "
                      f"is a folder"],
            category="games"))
    return findings


@rule("split-iso-missing-part", category="games")
def split_iso_missing_part(artefact_set):
    if not artefact_set.collected("games"):
        return None

    sets = {}
    for entry in title_rows(artefact_set):
        if entry.get("kind") != "file":
            continue
        parsed = split_part(entry.get("name"))
        if not parsed:
            continue
        base, index = parsed
        key = (entry.get("folder_key"), base.lower())
        record = sets.setdefault(key, {"base": base, "indices": set(),
                                       "folder_key": entry.get("folder_key"),
                                       "device": entry.get("device")})
        record["indices"].add(index)

    findings = []
    for record in sets.values():
        indices = record["indices"]
        missing = [index for index in range(max(indices) + 1)
                   if index not in indices]
        if not missing:
            continue
        names = [f"{record['base']}.{index}" for index in missing]
        absent = ("one of them is" if len(names) == 1
                  else f"{len(names)} of them are")
        findings.append(Finding(
            rule_id="split-iso-missing-part",
            severity="error",
            title="Part of a split-up game is missing",
            explanation=(
                f"'{record['base']}' was split into numbered parts to be "
                f"copied across, and {absent} not in the folder. The game "
                f"cannot start until every part is back together in the same "
                f"place."),
            fix=(f"Copy {_join(names)} into {record['folder_key']} from "
                 f"wherever this game was copied from. All the numbered parts "
                 f"have to sit in that one folder together."),
            evidence=[f"{record['folder_key']}: parts present "
                      f"{sorted(indices)}",
                      f"missing: {_join(names)}"],
            category="games"))
    return findings


def _join(names):
    if len(names) == 1:
        return names[0]
    return ", ".join(names[:-1]) + " and " + names[-1]


@rule("iso-zero-bytes", category="games")
def iso_zero_bytes(artefact_set):
    if not artefact_set.collected("games"):
        return None
    empty = [entry for entry in _iso_files(artefact_set)
             if size_of(entry) == 0]
    if not empty:
        return None
    count = len(empty)
    outcome = ("it will not start" if count == 1
               else "none of them will start")
    return Finding(
        rule_id="iso-zero-bytes",
        severity="error",
        title=("A game file is completely empty" if count == 1
               else "Some game files are completely empty"),
        explanation=(
            f"{counted(count, 'game file').capitalize()} on this console "
            f"{'contains' if count == 1 else 'contain'} nothing at all. That "
            f"happens when a copy was interrupted or the drive filled up "
            f"partway through, and {outcome}."),
        fix=(f"Delete {'it' if count == 1 else 'them'} and copy the "
             f"{'game' if count == 1 else 'games'} across again, letting "
             f"{'it' if count == 1 else 'each copy'} finish before "
             f"unplugging the drive."),
        evidence=[f"{entry.get('folder_key')}/{entry.get('name')}: 0 bytes"
                  for entry in empty[:5]],
        category="games")


@rule("iso-too-small", category="games")
def iso_too_small(artefact_set):
    if not artefact_set.collected("games"):
        return None
    suspect = []
    for entry in _iso_files(artefact_set):
        if str(entry.get("folder") or "").upper() != "PS3ISO":
            continue
        if split_part(entry.get("name")):
            continue
        size = size_of(entry)
        if size is None or size == 0:
            continue
        if size < MIN_PLAUSIBLE_PS3_ISO_BYTES:
            suspect.append(entry)
    if not suspect:
        return None
    count = len(suspect)
    return Finding(
        rule_id="iso-too-small",
        severity="warn",
        title=("A game file looks far too small to be complete" if count == 1
               else "Some game files look far too small to be complete"),
        explanation=(
            f"{counted(count, 'game').capitalize()} in the PS3ISO folder "
            f"{is_are(count)} smaller than any real PS3 game, so the copy "
            f"almost certainly stopped partway through. "
            f"{'It will' if count == 1 else 'They will'} either not appear at "
            f"all or will freeze soon after starting."),
        fix=(f"Copy {'it' if count == 1 else 'them'} across again from your "
             f"original, and wait for each copy to finish before unplugging "
             f"the drive or turning the console off."),
        evidence=[f"{entry.get('folder_key')}/{entry.get('name')}: "
                  f"{entry.get('size_human') or human_bytes(size_of(entry))}"
                  for entry in suspect[:5]],
        category="games")


def _iso_files(artefact_set):
    return [entry for entry in title_rows(artefact_set)
            if entry.get("kind") == "file"
            and str(entry.get("folder") or "").upper() in ISO_FOLDERS]

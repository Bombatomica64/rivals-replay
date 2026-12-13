"""Ability id -> name, for the ids that could be mapped. Everything else stays unnamed.

The bundle itself carries no names (only numeric ability ids). Names here come from third-party pages, not from the replay.
The second tuple element says where each name comes from:

* "atlasforge": atlasforge.gg ability page for that exact id
  (https://atlasforge.gg/marvel-rivals/heroes/<hero>/abilities/0/<id>).
* "cooldown": inferred. The ability id's cooldown length in the bundle (kind 34) matches exactly one ability of that hero
  on rivals.gs. A good guess, not a fact.
* "ult_event": the id is the ability_id of the hero's 'ultimate' events in the manifest; the name is the hero's ultimate
  on rivals.gs (only given when the hero has a single ultimate).
"""

ABILITY_NAMES: dict[int, tuple[str, str]] = {
    # Doctor Strange (1018)
    101851: ("Maelstrom of Madness", "atlasforge"),
    101854: ("Maelstrom of Madness (6 s cooldown id)", "cooldown"),
    101861: ("Pentagram of Farallah", "cooldown"),
    101871: ("Eye of Agamotto (ultimate)", "atlasforge"),
    101881: ("Price of Magic (passive)", "atlasforge"),
    101891: ("Cloak of Levitation", "atlasforge"),
    # The Hood (1066)
    106605: ("Abyssal Veil", "cooldown"),
    106641: ("Mantle of Oblivion", "cooldown"),
    106661: ("Void Walk", "cooldown"),
    106671: ("Demon of the End (ultimate)", "ult_event"),
}


def ability_name(ability_id: int | None) -> str | None:
    e = ABILITY_NAMES.get(ability_id) if ability_id is not None else None
    return e[0] if e else None


def ability_name_source(ability_id: int | None) -> str | None:
    e = ABILITY_NAMES.get(ability_id) if ability_id is not None else None
    return e[1] if e else None

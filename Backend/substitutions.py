"""Works out when players leave the pitch, which FPL's data does not say directly.

Everyone on the pitch has the same clock. A player who comes off keeps the minutes they
had while everyone else's carry on, so a frozen count means they are off.
"""

FROZEN_FOR = 2       # minutes behind the match before a player counts as off
NEW_SUB_FROZEN = 4   # FPL leaves new substitutes on 1 minute for a while


class PitchTracker:
    def __init__(self):
        self.players = {}      # (player id, fixture id) -> [minutes, match clock when they last rose]
        self.reported = set()

    def update(self, snap):
        """[(player id, fixture id, minutes)] for players found to be off since the last call."""
        minutes = {}   # fixture id -> {player id: minutes}
        for player_id, element in snap.live.items():
            for entry in element["explain"]:
                played = next((s["value"] for s in entry["stats"] if s["identifier"] == "minutes"), 0)
                if played:
                    minutes.setdefault(entry["fixture"], {})[player_id] = played

        off = []
        for fixture_id, played_by in minutes.items():
            clock = max(played_by.values())
            for player_id, played in played_by.items():
                key = player_id, fixture_id
                if key not in self.players or played > self.players[key][0]:
                    # A starter's minutes match the clock, so they show when it stopped for them
                    element = snap.live[player_id]
                    starter = element["stats"]["starts"] and len(element["explain"]) == 1
                    self.players[key] = [played, played if starter else clock]
                else:
                    self.players[key][0] = played   # FPL often takes a minute off afterwards
                needed = FROZEN_FOR if played > 1 else NEW_SUB_FROZEN
                if clock - self.players[key][1] >= needed and key not in self.reported:
                    self.reported.add(key)
                    off.append((player_id, fixture_id, played))
        return off

# v0.6.1

The *Rooms learned* sensor now explains what each room has learned.

## New

- Each room's attributes on *Rooms learned* include `stops_before_target_c`, `starts_below_target_c`, `cycles_needed` and a plain-language `summary`. The README documents how they are derived.

## Notes

No change to the heating decision path, configuration or entity IDs. These attributes are read-only views of the existing learned model.

This integration only requests heat from a relay; keep the boiler's own safety controls in place.

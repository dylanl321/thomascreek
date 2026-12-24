# The kitchen's wall tablet

Read `wall.md` first. Code: `hub/wallkitchen.py`; screens `kitchen` and `kitchen_cooking` in `hub/wall_starters.json`.

- **`tonight`** (card): tonight's dinner, when it is, how long the recipe takes and when to start, while that is still ahead.
- **`recipe`** (card): tonight's recipe. `params.part` is `steps` (default) or `ingredients`.
- **`{"when": "oven", "screen": "kitchen_cooking"}`** in `activities`: the tablet turns to the recipe while an oven is on, from
  three and a half hours before dinner time to an hour after, and only when tonight's dinner has a recipe. `moment` is `oven`.
  Two minutes after the oven goes off its own screen is back; "Main screen" goes there at once.
- Read only: a wall tablet doesn't have the right to run the ovens or their timers.
- With nothing planned, `tonight` lists the day's dinner ideas (`hub/smart.py`, the same as on the phones) and `recipe` shows
  the first of them. An idea is never planned by itself, and an oven never brings one up.
- A tap on `tonight`, an idea or `recipe` opens that recipe's page (`recipe:<slug>`, `wall-family.md`).

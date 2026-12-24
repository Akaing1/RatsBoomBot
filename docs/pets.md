# Pets and passives

Pets belong to a chatter globally. One pet can be equipped at a time, and its passive applies in every channel. The Silly Bat has Gamble Luck (+5 percentage points to gamble win chance). The Little Rat is a Common pet with a four-frame sprite.

Pet rarity and passive rarity are separate. Both use Common, Rare, and Ultra Rare tiers. Each summonable pet has a fixed passive from the catalog below. Administrator grants can override that passive for testing. The same pet can be equipped again without resetting its level or passive. Each chatter can own one of each pet type for now.

| Passive | Tier | Level 1 → level 50 | Effect |
| --- | --- | --- | --- |
| Loyalty Gain | Common | 10% → 15% | Extra earned loyalty points; excludes transfers, purchases, refunds, and gambling payouts |
| Boss Hunt Damage | Common | 10% → 20% | Extra damage on each Boss Hunt attack |
| Gamble Luck | Common | 5 → 7.5 percentage points | Added to the channel's gamble win chance, capped at 100% |
| Boss Hunt Profit | Common | 10% → 20% | Extra contribution and final hit point rewards |
| Rare Drop Luck | Rare | 1 → 5 percentage points | Added to the top contributor's mythical weapon roll |
| Kamikaze Luck | Rare | 5 → 10 percentage points | Added to the targeted `!kamikaze` hit chance |
| Second Chance | Ultra Rare | 10% fixed | Returns 10% of a lost currency-command `gamble` bet; the result still counts as a loss |

Scaling passives upgrade at levels 10, 20, 30, 40 and 50 in equal steps. Gamble Luck starts at +5 percentage points and adds 0.5 percentage points per milestone. Loyalty Gain starts at +10% and adds 1 percentage point per milestone. Fractional loyalty bonuses accumulate per viewer in each channel and pay out as whole points.

An equipped pet earns 10 XP per two-minute live watch payout in a points-enabled channel. Each interval counts once globally, including when switching pets. Level 2 takes 100 XP (20 minutes), and each subsequent level costs 20 more XP than the last. Excess XP carries into the next level until the pet reaches its cap. Switching pets preserves each pet’s progress.

Self-service acquisition is described below. The administrator grant tool can issue and equip a pet for a known Twitch identity. For example, grant Little Rat with its normal Loyalty Gain passive:

```bash
python -m scripts.grant_pet chatter_name --pet rat
```

For testing, add `--passive` to override the default. Available values are `loyalty_gain`, `raid_damage`, `gamble_odds`, `raid_profit`, `rare_drop_chance`, `kamikaze_odds`, and `gamble_loss_refund`. Regranting an owned rat equips the existing one; it does not replace its passive.

## Adding a pet

1. Put a transparent PNG sprite sheet in `assets/`, named after the pet (for example `Sleepy Fox.png`). New pet sheets use four equal 112 × 149 frames in a 448 × 149 strip; older assets may have different dimensions. Align the feet/contact baseline and leave room for the whole sprite. Review an animated preview before publishing.
2. Add a **new** numbered migration in `storage/migrations/` inserting its stable ID, display name, rarity (`common`, `rare`, or `ultra_rare`), URL-encoded asset path, frame count, and maximum level into `pet_definitions`. Register it in `storage/migrations/__init__.py`. Never edit an already applied migration to rename or update a pet; add a new migration.
3. Add its ID and fixed passive to `SUMMON_PASSIVES` in `pets/service.py`, add its ID to the allowed grant catalog, and optionally add a convenience grant method. The summon pool and Rates popup then use its seeded rarity automatically. Existing passives can be selected without adding new gameplay code.
4. Add a short selector to `scripts/grant_pet.py` (Sleepy Fox uses `--pet fox`). The script runs migrations, grants ownership, and equips the pet without resetting an existing copy.
5. The global profile renders the sprite from the database. For custom timing, add a pet-specific class in `web/templates/public/chatter_profile.html` and its animation in `web/static/css/style.css`. Sleepy Fox uses a 2.4-second breathing cycle. Respect the existing reduced-motion rule.
6. Check fresh-database seeding, repeat grants, the profile render, and the animation. Run the tests and open a PR against the current release.

After deployment, grant Sleepy Fox with:

```bash
sudo -u rats-bot .venv/bin/python -m scripts.grant_pet Ninjakaing --pet fox
```

Sleepy Fox is Common. Administrator grants use the fixed mappings below by default; `--passive` can override them for testing. Self-service summons use the fixed passives below.

## Summoning

- `!pets`: equipped pet, level, XP progress, active passive, and full collection link on the global profile / me page.
- `!pets buy ticket`, `!pets buy summon`, or `!pets buy summon ticket`: buy one global ticket for **50,000 loyalty points from the current channel**. Points must be enabled in that channel.
- `!pets summon` or `!pets summon ticket`: consume the oldest ticket. Tickets and ownership are global.
- `!pets equip <full pet name>`: equip an owned pet across all channels. The first summon auto-equips; later new pets leave the existing loadout alone.

| Pet | Rarity | Chance | Fixed summon passive | Duplicate refund |
| --- | --- | --- | --- | --- |
| Silly Bat | Common | 12.5% | Gamble Luck: +5 percentage points win chance | 12,500 points |
| Little Rat | Common | 12.5% | Loyalty Gain: +10% earned loyalty points | 12,500 points |
| Sleepy Fox | Common | 12.5% | Boss Hunt Damage: +10% damage | 12,500 points |
| Horned Wolf | Common | 12.5% | Boss Hunt Damage: +10% damage | 12,500 points |
| Royal Raven | Common | 12.5% | Boss Hunt Profit: +10% point rewards | 12,500 points |
| Honey Hen | Common | 12.5% | Loyalty Gain: +10% earned loyalty points | 12,500 points |
| Dog of the Sun | Common | 12.5% | Boss Hunt Profit: +10% point rewards | 12,500 points |
| Witch's Cat | Common | 12.5% | Gamble Luck: +5 percentage points win chance | 12,500 points |

Summons first roll rarity with 70% Common / 20% Rare / 10% UR weights, excluding empty tiers and normalizing the remaining weights. They then choose uniformly within that rarity. All eight pets are Common, so currently Common is 100% and each pet has a 12.5% chance. The Pets tab has an expandable Rates popup anchored to the Rates control, showing the standard rarity rates and the available pets in each tier. The rat keeps its stable internal ID and sprite URL after being renamed Little Rat. Migration 58 aligns previously owned UAT pets with these fixed mappings without changing equipment, level, or XP.

Duplicates return points to the channel where the pet was summoned, without loyalty bonuses or earned-point XP. Purchases and summons are atomic to prevent double spending. Existing pets are aligned with the selected mappings on migration.

### UAT check

1. Give a test chatter at least 50,000 channel points using the channel's moderator points command.
2. Run each purchase alias and confirm exactly 50,000 points is deducted per ticket.
3. Run `!pets summon`, then `!pets`, and check the sprite and collection on the linked profile.
4. Obtain a second pet and run `!pets equip Little Rat` (or its full name). Check that it is equipped in another channel too.
5. Summon a duplicate and verify the refund against the table in the summon channel, even if the ticket was purchased elsewhere.
6. Confirm an empty balance cannot buy and an empty ticket inventory cannot summon.

### Horned Wolf preview

Migration 59 adds Horned Wolf with the approved four-frame artwork in `assets/Horned Wolf.png`. The pixel-art strip synchronizes subtle breathing with the tail rising on inhale and lowering on exhale. The profile plays the four frames using its existing CSS sprite animation at a 1.2-second cycle; no generated GIF or procedural breathing warp is used. Frames are packed into equal cells with a shared ground baseline.

Grant and equip it for UAT preview: `sudo -u rats-bot .venv/bin/python -m scripts.grant_pet <tester_login> --pet wolf`. An owned wolf can also be equipped with `!pets equip Horned Wolf`.


### Royal Raven

Migration 60 adds Common Royal Raven with the fixed Boss Hunt Profit passive: +10% contribution and final-hit point rewards at level 1, scaling to +20% at level 50. The approved crownless gold-highlight artwork uses four equal 112 × 149 frames in `assets/Royal Raven.png`. Its 1.29-second idle keeps the feet planted and includes a short blink, using the same frame timing as the approved preview. Reduced-motion preferences disable the animation.

Grant and equip for UAT: `sudo -u rats-bot .venv/bin/python -m scripts.grant_pet <tester_login> --pet raven`. Owners can use `!pets equip Royal Raven`.

### Witch's Cat

Migration 62 adds Common Witch's Cat with Gamble Luck: +5 percentage points to gamble win chance at level 1, scaling to +7.5 at level 50. The approved upright black cat and wide-brimmed white witch hat use four equal 112 × 149 frames in `assets/Witch's Cat.png`. The 1.2-second breathing, blink, and tail-wave loop is anchored to the front paws to avoid horizontal drift. Reduced-motion preferences disable animation.

Grant and equip for UAT: `sudo -u rats-bot .venv/bin/python -m scripts.grant_pet Ninjakaing --pet cat`. Owners can use `!pets equip Witch's Cat`.

### Dog of the Sun

A regal companion of the solar court, sharing the spoils of victory with its keeper.

Migration 63 adds Common Dog of the Sun with fixed Boss Hunt Profit (Raid Profit): +10% raid point rewards at level 1, scaling to +20% at level 50. Its golden and ivory fur, amber eyes, tennis ball held in its jaws, and rotating solar halo use the approved four-frame sheet in `assets/Dog of the Sun.png`. Vertical breathing, tail wagging, and the halo play at 250 ms per frame (one-second loop) in both the equipped profile and collection. Reduced-motion preferences disable animation.

Grant and equip for UAT: `sudo -u rats-bot .venv/bin/python -m scripts.grant_pet Ninjakaing --pet dog`. Owners can use `!pets equip Dog of the Sun`.

### Honey Hen

Migration 64 adds Common Honey Hen with Loyalty Gain: +10% earned loyalty points at level 1. This completes two Common pets for each of the four Common passives. The approved honey-and-cream chicken, heart-shaped comb, cheek freckles, and open honey jar with an amber spill use `assets/Honey Hen.png`, a 448 × 149 strip of four 112 × 149 frames. Both profile and collection play at 300 ms per frame (1.2-second loop), with reduced-motion support.

Grant and equip for UAT: `sudo -u rats-bot .venv/bin/python -m scripts.grant_pet Ninjakaing --pet hen`. Owners can use `!pets equip Honey Hen`.

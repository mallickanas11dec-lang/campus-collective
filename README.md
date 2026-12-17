# Swiggy Campus Collective: prototype website

A working Flask prototype for the Campus Collective case idea.

## Run it

```
pip install -r requirements.txt
python app.py
```

Open http://127.0.0.1:5000. A local SQLite file, `collective.db`, is created on first run. Delete it to start fresh.

## Pages

| Page | What it shows |
|---|---|
| `/` | The idea, ₹85 vs ₹65 comparison, how it works, key numbers |
| `/order` | Student flow: campus menu, 10 PM cutoff countdown, live cart with savings, place order |
| `/pickup/<code>` | QR pickup pass with the saving vs regular delivery |
| `/my-orders` | Find your orders by phone number |
| `/ops` | Campus team console: batches by restaurant, hostel sorting, QR hand-over, live GOV and contribution |
| `/economics` | Break-even calculator with pessimistic, base, optimistic and mature-campus presets |

## Demo script (2 minutes)

1. Home page: the ₹85 vs ₹65 hook.
2. Order: add a roll and a dosa, see "You save ₹…", place the order.
3. Pickup pass: show the QR code.
4. Ops console: click "Add a morning of orders" to fill the day, show restaurant batches and hostel sorting.
5. Type your order code into "Scan to hand over": it flips to Collected.
6. Economics: click Base, then "Mature campus, all meals" to show break-even being cleared.

## Settings

Change the constants at the top of `app.py`: campus name, cutoff hour, pickup window, campus fee, commission and costs. The menu is seeded from `SEED_MENU`.

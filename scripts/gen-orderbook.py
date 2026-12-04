#!/usr/bin/env python3
"""Generates the back-office order book and its answer key.

    scripts/gen-orderbook.py

Writes apps/sofa-orders-sapi/src/main/resources/data/orderbook.json (served by the System API's
back-office routes) and scripts/orderbook-answers.json (read only by morning_check.py, to score a
run). The shop, its stores, advisors and customers are invented. Dates are day offsets from today,
like orders.json, so the book never ages and the answer key never changes.

The shop's rule, the one the morning check applies:
  a made-to-order piece reaches the customer TRANSIT_DAYS after it leaves the workshop, so an open
  order is late when, for a piece not yet in the warehouse, estimatedReadyOn + TRANSIT_DAYS falls
  after promisedDeliveryOn, the date promised to the customer at the sale.
  A booked delivery must move when its date falls before that same day.
  The customer already knows when the order has an OPEN case in the DELAY category.
"""
import json
import random
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "apps/sofa-orders-sapi/src/main/resources/data"
TRANSIT_DAYS = 7
rng = random.Random(7)

STORES = {
    "Paris Rive Gauche": ["Claire Fontaine", "Hugo Lambert"],
    "Paris Rive Droite": ["Nadia Haddad", "Thomas Leroy"],
    "Lyon": ["Inès Garnier", "Paul Mercier"],
    "Bordeaux": ["Élodie Roux", "Karim Benali"],
    "Nantes": ["Manon Girard", "Lucas Morel"],
    "Lille": ["Sarah Dumont"],
    "Marseille": ["Yanis Ferhat"],
    "Online": ["Online care team"],
}

WORKSHOPS = {
    "upholstery": ("Upholstery workshop, Porto", ["FABRIC_RECEIVED", "FRAME_BUILT", "UPHOLSTERY", "QUALITY_CHECK", "SHIPPED_TO_WAREHOUSE"]),
    "leather": ("Leather workshop, Tuscany", ["LEATHER_CUT", "FRAME_BUILT", "UPHOLSTERY", "QUALITY_CHECK", "SHIPPED_TO_WAREHOUSE"]),
    "joinery": ("Joinery workshop, Lyon", ["WOOD_CUT", "ASSEMBLY", "FINISHING", "QUALITY_CHECK", "SHIPPED_TO_WAREHOUSE"]),
    "marble": ("Marble workshop, Carrara", ["SLAB_SELECTED", "CUTTING", "POLISHING", "QUALITY_CHECK", "SHIPPED_TO_WAREHOUSE"]),
    "lacquer": ("Lacquer workshop, Valencia", ["PANELS_CUT", "ASSEMBLY", "LACQUERING", "QUALITY_CHECK", "SHIPPED_TO_WAREHOUSE"]),
}

MADE_TO_ORDER = [
    ("Lune 3-seater sofa", "upholstery", ["Bouclé fabric, ivory", "Velvet, forest green", "Linen, sand"]),
    ("Dune corner sofa", "upholstery", ["Velvet, terracotta", "Bouclé fabric, ivory", "Wool, charcoal"]),
    ("Brume armchair", "upholstery", ["Linen, sand", "Velvet, midnight blue"]),
    ("Pli armchair", "leather", ["Cognac leather", "Black leather"]),
    ("Sillon 2-seater sofa", "leather", ["Cognac leather", "Taupe leather"]),
    ("Halo bench", "joinery", ["Natural ash, 160 cm", "Smoked oak, 140 cm"]),
    ("Arc dining table", "joinery", ["Smoked oak, 240 cm", "Natural ash, 200 cm"]),
    ("Cime bookcase", "joinery", ["Walnut, 5 shelves", "Natural ash, 4 shelves"]),
    ("Halo dining table", "marble", ["Carrara marble top, 220 cm", "Green marble top, 180 cm"]),
    ("Orbite coffee table", "marble", ["Travertine, round 90 cm", "Carrara marble, oval"]),
    ("Ligne sideboard", "lacquer", ["Lacquer, ochre", "Lacquer, deep red", "Lacquer, ivory"]),
    ("Nuage bed, 160 x 200", "upholstery", ["Linen headboard, sand", "Velvet headboard, sage"]),
]
FROM_STOCK = [("Orbe coffee table", "Smoked oak"), ("Lys floor lamp", "Brushed brass"),
              ("Onde rug, 200 x 300", "Wool, ecru"), ("Cube side table", "Black oak")]

DELAY_REASONS = {
    "upholstery": ["The fabric reached the workshop two weeks later than planned.",
                   "A frame failed the quality check and is being rebuilt.",
                   "A strike at the port held the fabric shipment for ten days."],
    "leather": ["The tannery delivered the hides three weeks late.",
                "The first leather cut had a flaw; new hides were ordered."],
    "joinery": ["The oak boards were too wet and had to dry longer.",
                "A machine breakdown stopped the workshop for a week."],
    "marble": ["The marble slab cracked during cutting; a new slab was ordered.",
               "The quarry delivered the slab late."],
    "lacquer": ["The lacquer needed a second coat after a finish defect.",
                "The workshop closed for two weeks of maintenance."],
}

FIRST = ["Camille", "Julien", "Léa", "Sofia", "Antoine", "Chloé", "Mathieu", "Emma", "Louis", "Inès",
         "Hélène", "Nicolas", "Jeanne", "Pierre", "Lucie", "Maxime", "Alice", "Romain", "Anaïs", "Victor",
         "Margaux", "Samuel", "Zoé", "Adrien", "Clara", "Bastien", "Elsa", "Damien", "Noémie", "Olivier",
         "Pauline", "Rémi", "Salomé", "Tristan", "Yasmine", "Gaël", "Mélanie", "Hugo", "Lina", "Fabien"]
LAST = ["Martin", "Bernard", "Dubois", "Rossi", "Lefèvre", "Moreau", "Laurent", "Simon", "Michel", "Garcia",
        "David", "Bertrand", "Roux", "Vincent", "Fournier", "Morel", "Girard", "André", "Mercier", "Blanc",
        "Guérin", "Boyer", "Chevalier", "Robin", "Masson", "Sanchez", "Gauthier", "Perrin", "Nicolas", "Lemaire",
        "Duval", "Henry", "Brun", "Faure", "Rousseau", "Clément", "Fontaine", "Picard", "Renaud", "Marchand"]

ADDRESSES = {
    "Paris Rive Gauche": ["Paris 6e", "Paris 7e", "Paris 14e", "Paris 15e", "Boulogne-Billancourt"],
    "Paris Rive Droite": ["Paris 8e", "Paris 16e", "Paris 17e", "Neuilly-sur-Seine", "Levallois-Perret"],
    "Lyon": ["Lyon 6e", "Lyon 2e", "Villeurbanne", "Écully"],
    "Bordeaux": ["Bordeaux", "Mérignac", "Pessac", "Arcachon"],
    "Nantes": ["Nantes", "Rezé", "Saint-Herblain", "La Baule"],
    "Lille": ["Lille", "Marcq-en-Barœul", "Lambersart"],
    "Marseille": ["Marseille 8e", "Aix-en-Provence", "Cassis"],
    "Online": ["Rennes", "Toulouse", "Strasbourg", "Annecy", "Dijon"],
}

used_names = {"Camille Martin", "Julien Bernard", "Léa Dubois", "Sofia Rossi"}


def customer(n):
    while True:
        name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
        if name not in used_names:
            used_names.add(name)
            break
    slug = name.lower()
    for a, b in (("é", "e"), ("è", "e"), ("ë", "e"), ("ï", "i"), ("î", "i"), ("ç", "c"), ("à", "a"), ("ô", "o"), ("œ", "oe")):
        slug = slug.replace(a, b)
    # 06 39 98 xx xx is the range the French regulator keeps for fiction.
    return {"name": name, "email": slug.replace(" ", ".") + "@example.com",
            "phone": f"+33 6 39 98 {n // 100 % 100:02d} {n % 100:02d}"}


def line_mto(line_id, po, kind, product, options, ready_promised, ready_estimated, progress, reason=None):
    workshop, stages = WORKSHOPS[kind]
    done = stages[:progress]
    left = stages[progress + 1:] if progress < len(stages) else []
    current = stages[progress] if progress < len(stages) else "DONE"
    line = {
        "lineId": line_id, "product": product, "options": options, "madeToOrder": True,
        "status": "IN_WAREHOUSE" if current == "DONE" else ("AWAITING_PRODUCTION" if progress == 0 and current == stages[0] and ready_estimated > 30 else "IN_PRODUCTION"),
        "production": {
            "supplierOrder": po, "workshop": workshop, "stagesDone": done, "currentStage": current,
            "stagesLeft": left, "promisedReadyOn": ready_promised, "estimatedReadyOn": ready_estimated,
        },
    }
    if reason:
        line["production"]["delayReason"] = reason
    return line


def make_order(n, story):
    """story: on_time | absorbed | late | late_known | late_booked | late_closed_case | on_time_other_case | late_multi"""
    store = rng.choice(list(STORES))
    order_id = f"SO-{31000 + n}"
    po_base = 81000 + n * 3
    promised_delivery = rng.randint(12, 70)
    ordered_on = promised_delivery - rng.randint(70, 110)
    lines, cases = [], []
    delivery = {"status": "NOT_BOOKED", "note": "The delivery is booked once every piece reaches our warehouse."}

    def pick():
        product, kind, opts = rng.choice(MADE_TO_ORDER)
        return product, kind, rng.choice(opts)

    product, kind, opts = pick()
    # The workshop's own promise leaves room for transit plus a few days of buffer.
    ready_promised = promised_delivery - TRANSIT_DAYS - rng.randint(3, 10)
    late_by = 0
    reason = None
    if story in ("on_time", "on_time_other_case"):
        ready_estimated = ready_promised
    elif story == "absorbed":
        buffer = promised_delivery - TRANSIT_DAYS - ready_promised
        ready_estimated = ready_promised + rng.randint(1, buffer)
        reason = rng.choice(DELAY_REASONS[kind])
    else:
        late_by = rng.randint(4, 24)
        ready_estimated = promised_delivery - TRANSIT_DAYS + late_by
        reason = rng.choice(DELAY_REASONS[kind])

    if ready_estimated <= 0 and story in ("on_time", "on_time_other_case"):
        progress = len(WORKSHOPS[kind][1])  # done, in the warehouse
    else:
        span = max(1, ready_estimated)
        progress = max(0, min(4, 4 - span // 9))
    lines.append(line_mto(1, f"PO-{po_base}", kind, product, opts, ready_promised, ready_estimated, progress, reason))

    if story == "late_multi":
        # A second made-to-order piece that is on time: the order is still late because of the first.
        p2, k2, o2 = pick()
        while k2 == kind:
            p2, k2, o2 = pick()
        r2 = promised_delivery - TRANSIT_DAYS - rng.randint(4, 9)
        lines.append(line_mto(2, f"PO-{po_base + 1}", k2, p2, o2, r2, r2, max(0, min(4, 4 - max(1, r2) // 9))))
    elif rng.random() < 0.3:
        p2, o2 = rng.choice(FROM_STOCK)
        lines.append({"lineId": len(lines) + 1, "product": p2, "options": o2, "madeToOrder": False, "status": "IN_WAREHOUSE"})

    all_done = all(l["status"] == "IN_WAREHOUSE" for l in lines)
    if story == "late_booked":
        # Booked on the workshop's first estimate; the workshop then slipped.
        d = max(3, ready_promised + TRANSIT_DAYS)
        delivery = {"status": "BOOKED", "slot": {"slotId": f"D{d}-AM", "date": d, "window": "08:00-12:00"},
                    "address": rng.choice(ADDRESSES[store])}
    elif all_done:
        d = max(3, promised_delivery - rng.randint(0, 6))
        delivery = {"status": "BOOKED", "slot": {"slotId": f"D{d}-PM", "date": d, "window": "13:00-17:00"},
                    "address": rng.choice(ADDRESSES[store])}

    case_no = 900 + n
    if story == "late_known":
        cases.append({"caseId": f"CARE-{case_no}", "category": "DELAY", "status": "OPEN", "openedOn": -rng.randint(1, 6),
                      "summary": "Customer called to ask for the delivery date; we said we would call back once the workshop confirms."})
    elif story == "late_closed_case":
        cases.append({"caseId": f"CARE-{case_no}", "category": "DELAY", "status": "CLOSED", "openedOn": -rng.randint(25, 40),
                      "summary": "Earlier delay on the fabric; customer told and agreed. Closed after the workshop confirmed."})
    elif story == "on_time_other_case":
        cases.append({"caseId": f"CARE-{case_no}", "category": rng.choice(["OTHER", "DAMAGE"]), "status": "OPEN", "openedOn": -rng.randint(1, 10),
                      "summary": "Customer asked to add a cushion in the same fabric." if rng.random() < 0.5 else "A side table from an earlier order arrived with a scratch."})

    status = "READY_FOR_DELIVERY" if all_done else ("CONFIRMED" if all(l.get("production", {}).get("stagesDone") == [] for l in lines if l["madeToOrder"]) else "IN_PRODUCTION")
    order = {
        "orderId": order_id, "customer": customer(n), "orderedOn": ordered_on, "store": store,
        "advisor": rng.choice(STORES[store]), "promisedDeliveryOn": promised_delivery, "status": status,
        "lines": lines, "delivery": delivery,
    }
    if cases:
        order["cases"] = cases
    return order


def answer(order):
    """The rule, applied to one order. None when the order is on time."""
    if order["status"] in ("DELIVERED", "CANCELLED"):
        return None
    arrivals = [l["production"]["estimatedReadyOn"] + TRANSIT_DAYS for l in order["lines"]
                if l.get("madeToOrder") and l.get("production") and l["production"]["currentStage"] != "DONE"]
    if not arrivals or max(arrivals) <= order["promisedDeliveryOn"]:
        return None
    arrival = max(arrivals)
    slot = (order["delivery"].get("slot") or {}) if order["delivery"]["status"] == "BOOKED" else {}
    return {
        "orderId": order["orderId"],
        "store": order["store"],
        "advisor": order["advisor"],
        "daysLate": arrival - order["promisedDeliveryOn"],
        "newDeliveryOn": arrival,
        "alreadyKnows": any(c["category"] == "DELAY" and c["status"] == "OPEN" for c in order.get("cases", [])),
        "moveDelivery": bool(slot) and slot["date"] < arrival,
    }


def main():
    stories = (["on_time"] * 104 + ["absorbed"] * 16 + ["late"] * 9 + ["late_multi"] * 2 + ["late_known"] * 4
               + ["late_booked"] * 3 + ["late_closed_case"] * 2 + ["on_time_other_case"] * 3)
    rng.shuffle(stories)
    book = [make_order(i + 1, s) for i, s in enumerate(stories)]

    # The Care Desk's own demo orders are part of the book too.
    care = json.loads((DATA / "orders.json").read_text())["orders"]
    answers = [a for a in (answer(o) for o in care + book) if a]
    open_count = sum(1 for o in care + book if o["status"] not in ("DELIVERED", "CANCELLED"))

    # One order per line: small enough for the System API to read on every call, and readable in a diff.
    rows = ",\n".join("  " + json.dumps(o, ensure_ascii=False) for o in book)
    (DATA / "orderbook.json").write_text(
        '{\n "_comment": "Invented back-office order book, generated by scripts/gen-orderbook.py. Dates are day offsets from today.",\n'
        f' "transitDays": {TRANSIT_DAYS},\n "orders": [\n{rows}\n ]\n}}\n')
    key = {"_comment": "Answer key for the morning check, generated with orderbook.json. Days are offsets from today.",
           "openOrders": open_count, "lateOrders": sorted(answers, key=lambda a: a["orderId"])}
    (ROOT / "scripts/orderbook-answers.json").write_text(json.dumps(key, ensure_ascii=False, indent=1) + "\n")
    known = sum(a["alreadyKnows"] for a in answers)
    move = sum(a["moveDelivery"] for a in answers)
    print(f"{open_count} open orders, {len(answers)} late ({known} already know, {move} deliveries to move)")


if __name__ == "__main__":
    main()

"""Places (owner request 2026-12-16): the top bar's tab for everything about a person's own
map places, in one spot: their place lists, Home & Work, location tracking, their own
placefiles and their placefile links for GR2Analyst. Each is its own page with the same tabs."""

from django.urls import reverse

from . import config


def tabs(current):
    items = [
        ("lists", "My place lists", reverse("place-lists")),
        ("home", "Home & Work", reverse("places-home")),
        ("tracking", "Location tracking", reverse("places-tracking")),
        ("placefiles", "My placefiles", reverse("places-placefiles")),
    ]
    if config.get()["feeds"]:
        items.append(("gr", "Placefiles for GR2Analyst", reverse("places-gr")))
    return {"hub_tabs": items, "hub_tab": current}

"""Recognize only Studio's question about downloading the user's cloud presets."""


def is_preset_question(text):
    # GTK sometimes wraps mid-word or inserts a zero-width space. Keep the
    # whole sentence, direction of transfer and exact list of settings.
    normalized = "".join(text.replace("\u200b", "").split())
    prefix = ("Do you want to synchronize your personal data from Bambu Cloud? "
              "It contains the following information: ")
    return any(normalized == (prefix + items).replace(" ", "") for items in (
        "1. Process presets 2. Filament presets",
        "1. Process presets 2. Filament presets 3. Printer presets",
        "1. The Process presets 2. The Filament presets",
        "1. The Process presets 2. The Filament presets 3. The Printer presets",
    ))


def classify_labels(labels):
    """Distinguish unavailable accessibility text from a different question."""
    body = " ".join(text for text in labels if text.strip() not in ("Yes", "No", "Synchronization")).strip()
    if not body:
        return "missing"
    return "match" if is_preset_question(body) else "different"


def inspect_prompt():
    import pyatspi as spi

    windows = [window for app in spi.Registry.getDesktop(0) if app and app.name == "bambu-studio"
               for window in app if window and window.name == "Synchronization"
               and window.getRole() in (spi.ROLE_DIALOG, spi.ROLE_FRAME)
               and window.getState().contains(spi.STATE_SHOWING)]
    if not windows:
        return "missing"
    if len(windows) != 1:
        return "different"
    labels = spi.findAllDescendants(windows[0], lambda n: n.getRole() == spi.ROLE_LABEL
                                    and n.getState().contains(spi.STATE_SHOWING))
    return classify_labels([label.name or "" for label in labels])


if __name__ == "__main__":
    print(inspect_prompt())

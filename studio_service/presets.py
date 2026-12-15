"""Recognize only Studio's question about downloading the user's cloud presets."""
import sys


def is_preset_question(text):
    prefix = ("Do you want to synchronize your personal data from Bambu Cloud? "
              "It contains the following information: ")
    return " ".join(text.split()) in {
        prefix + "1. Process presets 2. Filament presets",
        prefix + "1. Process presets 2. Filament presets 3. Printer presets",
        prefix + "1. The Process presets 2. The Filament presets 3. The Printer presets",
    }


def confirmed_prompt():
    import pyatspi as spi

    windows = [window for app in spi.Registry.getDesktop(0) if app and app.name == "bambu-studio"
               for window in app if window and window.name == "Synchronization"
               and window.getRole() in (spi.ROLE_DIALOG, spi.ROLE_FRAME)
               and window.getState().contains(spi.STATE_SHOWING)]
    if len(windows) != 1:
        return False
    labels = spi.findAllDescendants(windows[0], lambda n: n.getRole() == spi.ROLE_LABEL
                                    and n.getState().contains(spi.STATE_SHOWING) and n.name)
    return len(labels) == 1 and is_preset_question(labels[0].name)


if __name__ == "__main__":
    sys.exit(0 if confirmed_prompt() else 1)

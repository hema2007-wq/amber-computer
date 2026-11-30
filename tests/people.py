"""Test-only passphrases. The shipped entry points have no way to supply one."""

PASSPHRASE = "correct-horse-test-only"
MANAGER = "priya.manager"
ENGINEER = "arun.engineer"


def enrol(app) -> None:
    for name in (MANAGER, ENGINEER):
        if not app.auth.is_enrolled(name):
            app.auth.enrol(name, PASSPHRASE)


def principal(app, name=MANAGER):
    return app.auth.verify(name, PASSPHRASE)

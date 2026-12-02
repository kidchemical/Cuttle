"""Ctrl+T opens a new space from the shell and from inside a chat pane frame."""
from .test_app_shell_layout import ShellWorld, _load_shell, _open
from .test_shared_diff_modal import browser, static_server  # noqa: F401


def test_ctrl_t_opens_new_space(browser, static_server):
    world = ShellWorld()
    context, page, errors, blocked = _open(browser, static_server, world)
    try:
        _load_shell(page, static_server)
        before = page.evaluate("spacesState.spaces.length")

        page.locator('body').press('Control+t')
        page.wait_for_function(f"spacesState.spaces.length === {before + 1}")
        page.keyboard.press('Escape')  # leave the auto-started rename

        frame = page.frame_locator('.shell-main iframe').first
        frame.locator('body').press('Control+t')
        page.wait_for_function(f"spacesState.spaces.length === {before + 2}")
        active = page.evaluate("spacesState.active")
        assert active == page.evaluate("spacesState.spaces[spacesState.spaces.length - 1].id")
        assert not errors, errors
    finally:
        context.close()

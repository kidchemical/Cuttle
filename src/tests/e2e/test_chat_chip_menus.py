"""Composer chip config modal — real-Chromium behavior.

Clicking the project chip opens a centered modal with Project + Branch
dropdowns; clicking an agent chip opens one with Agent + Model + Effort
dropdowns. Uses the shared isolated API from `test_shared_diff_modal`.
"""

from __future__ import annotations

import json
import pytest
from playwright.sync_api import expect

from .control_helpers import shot
from .test_shared_diff_modal import (  # noqa: F401
    IsolatedAPI,
    apply_request_guard,
    browser,
    static_server,
    surface,
)

PROJECT_CHIP = "#chatSlashChipsRow .slash-command-chip--project"
AGENT_CHIP = "#chatSlashChipsRow .slash-command-chip[data-chip-index]"
MODAL = "#chipConfigModal"


@pytest.mark.parametrize('width', [390, 1280])
def test_chip_dropdowns_overlay_their_own_control_without_moving_modal(surface, width):
    page, _api, errors = surface('chat_page.html')
    page.set_viewport_size({'width': width, 'height': 900})
    page.add_style_tag(content='*, *::before, *::after { transition: none !important; animation: none !important; }')
    _route_branches(page)
    _route_opencode_models(page, 150)
    _add_agent_chip(page, 'opencode')
    for chip, ids in [(PROJECT_CHIP, ['chipConfigProject', 'chipConfigBranch']),
                      (AGENT_CHIP, ['chipConfigAgent', 'chipConfigModel', 'chipConfigEffort'])]:
        page.locator(chip).first.click()
        modal = page.locator(MODAL + ' .chip-config-modal')
        expect(modal).to_be_visible()
        for select_id in ids:
            trigger = page.locator('.cuttle-combo[data-for="' + select_id + '"] .cuttle-combo-trigger')
            expect(trigger).to_be_enabled()
            before = modal.bounding_box()
            button = trigger.bounding_box()
            trigger.click()
            popup = page.locator('.cuttle-combo-popup')
            expect(popup).to_be_visible()
            assert popup.evaluate("el => getComputedStyle(el).position") == 'fixed'
            assert popup.evaluate("el => el.matches(':popover-open')")
            assert modal.bounding_box() == before
            menu = popup.bounding_box()
            assert abs(menu['y'] - button['y'] - button['height'] + 1) < 1
            assert abs(menu['x'] - button['x']) < 2
            page.screenshot(path=shot(f'dropdown-chip-{select_id}-{width}.png'))
            page.keyboard.press('Escape')
            expect(popup).to_have_count(0)
            expect(modal).to_be_visible()
        # Closing the modal with a menu open must also remove its overlay.
        trigger.click()
        page.locator('#chipConfigClose').click()
        expect(page.locator('.cuttle-combo-popup')).to_have_count(0)
    assert not errors, errors


def _route_branches(page):
    def handler(route):
        body = {
            "success": True,
            "data": [
                {"name": "main", "current": True, "remote": False},
                {"name": "dev", "current": False, "remote": False},
            ],
            "current": "main",
        }
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/git/branches*", handler)


def _route_opencode_models(page, count):
    def handler(route):
        body = {
            "success": True,
            "models": [{"id": "model-%d" % i, "label": "Model %d" % i} for i in range(count)],
            "preferredModel": "",
            "count": count,
        }
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/opencode/models*", handler)


def _add_agent_chip(page, agent="cursor"):
    box = page.locator("#chatInput")
    box.wait_for(state="visible")
    box.click()
    box.type("/" + agent)
    page.wait_for_selector("#chatSlashCommandMenu .slash-command-item", timeout=4000)
    page.locator("#chatSlashCommandMenu .slash-command-item-main").first.click()
    page.locator(AGENT_CHIP).first.wait_for(state="visible")


def _add_cursor_chip(page):
    _add_agent_chip(page, "cursor")


def test_project_chip_opens_modal_with_project_and_branch_dropdowns(surface):
    page, _api, errors = surface("chat_page.html")
    _route_branches(page)
    chip = page.locator(PROJECT_CHIP).first
    chip.wait_for(state="visible")
    chip.click()
    modal = page.locator(MODAL)
    modal.wait_for(state="visible")
    assert modal.locator("#chipConfigTitle").inner_text() == "Working project"
    proj = modal.locator("#chipConfigProject")
    assert proj.count() == 1
    assert "Cuttle" in proj.locator("option").first.inner_text()
    # Branch dropdown populates (async) from the routed branches.
    branch = modal.locator("#chipConfigBranch")
    page.wait_for_function(
        "() => { const s = document.querySelector('#chipConfigBranch');"
        " return s && !s.disabled && s.querySelectorAll('option').length >= 2; }",
        timeout=4000,
    )
    assert branch.locator("option", has_text="dev").count() >= 1
    assert not errors, errors


def test_project_modal_switches_branch(surface):
    page, api, errors = surface("chat_page.html")
    _route_branches(page)
    chip = page.locator(PROJECT_CHIP).first
    chip.wait_for(state="visible")
    chip.click()
    page.wait_for_function(
        "() => { const s = document.querySelector('#chipConfigBranch');"
        " return s && !s.disabled; }",
        timeout=4000,
    )
    page.evaluate(
        "() => { const s = document.querySelector('#chipConfigBranch');"
        " s.value = 'dev'; s.dispatchEvent(new Event('change', { bubbles: true })); }"
    )
    page.wait_for_timeout(150)
    posts = [r for r in api.requests if r[0] == "/api/git/branch"]
    assert posts, "expected a POST /api/git/branch"
    payload = json.loads(posts[-1][2])
    assert payload["action"] == "switch"
    assert payload["branch"] == "dev"
    assert not errors, errors


def test_project_modal_closes_on_done_and_escape(surface):
    page, _api, errors = surface("chat_page.html")
    _route_branches(page)
    chip = page.locator(PROJECT_CHIP).first
    chip.wait_for(state="visible")
    chip.click()
    assert page.locator(MODAL).first.is_visible()
    page.locator("#chipConfigDone").click()
    page.wait_for_timeout(30)
    assert not page.locator(MODAL).first.is_visible()
    chip.click()
    assert page.locator(MODAL).first.is_visible()
    page.keyboard.press("Escape")
    page.wait_for_timeout(30)
    assert not page.locator(MODAL).first.is_visible()
    assert not errors, errors


def test_agent_chip_opens_modal_with_agent_model_effort(surface):
    page, _api, errors = surface("chat_page.html")
    _add_cursor_chip(page)
    page.locator(AGENT_CHIP).first.click()
    modal = page.locator(MODAL)
    modal.wait_for(state="visible")
    assert modal.locator("#chipConfigTitle").inner_text() == "Agent"
    agent = modal.locator("#chipConfigAgent")
    assert agent.count() == 1
    labels = agent.locator("option").all_inner_texts()
    assert any("Cursor" in t for t in labels)
    assert modal.locator("#chipConfigModel").count() == 1
    assert not errors, errors


def test_agent_modal_switches_agent_to_muse(surface):
    page, _api, errors = surface("chat_page.html")
    _add_cursor_chip(page)
    page.locator(AGENT_CHIP).first.click()
    page.locator(MODAL).wait_for(state="visible")
    page.evaluate(
        "() => { const s = document.querySelector('#chipConfigAgent');"
        " s.value = 'muse'; s.dispatchEvent(new Event('change', { bubbles: true })); }"
    )
    page.wait_for_timeout(80)
    assert page.locator(MODAL).first.is_visible()
    assert page.locator("#chipConfigTitle").inner_text() == "Agent"
    # Muse supports effort -> an Effort dropdown appears.
    effort = page.locator("#chipConfigEffort")
    assert effort.count() == 1
    opts = effort.locator("option").all_inner_texts()
    assert opts
    assert all("effort" not in t.lower() for t in opts), opts
    assert not errors, errors


def test_agent_modal_combobox_search_filters_and_picks(surface):
    page, _api, errors = surface("chat_page.html")
    _add_cursor_chip(page)
    page.locator(AGENT_CHIP).first.click()
    page.locator(MODAL).wait_for(state="visible")
    combo = page.locator('.cuttle-combo[data-for="chipConfigAgent"]')
    combo.locator(".cuttle-combo-trigger").click()
    popup = page.locator('.cuttle-combo-popup')
    search = popup.locator(".cuttle-combo-search")
    search.wait_for(state="visible")
    search.fill("mus")
    page.wait_for_timeout(50)
    options = popup.locator(".cuttle-combo-option")
    texts = options.all_inner_texts()
    assert any("Muse" in t for t in texts), texts
    assert all("Cursor" not in t for t in texts), texts
    options.first.click()
    page.wait_for_timeout(80)
    assert page.locator("#chipConfigAgent").input_value() == "muse"
    assert page.locator("#chipConfigTitle").inner_text() == "Agent"
    assert not errors, errors


def test_project_modal_combobox_search_filters_branches(surface):
    page, api, errors = surface("chat_page.html")
    _route_branches(page)
    chip = page.locator(PROJECT_CHIP).first
    chip.wait_for(state="visible")
    chip.click()
    page.locator(MODAL).wait_for(state="visible")
    page.wait_for_function(
        "() => { const s = document.querySelector('#chipConfigBranch');"
        " return s && !s.disabled && s.querySelectorAll('option').length >= 2; }",
        timeout=4000,
    )
    combo = page.locator('.cuttle-combo[data-for="chipConfigBranch"]')
    combo.locator(".cuttle-combo-trigger").click()
    popup = page.locator('.cuttle-combo-popup')
    search = popup.locator(".cuttle-combo-search")
    search.wait_for(state="visible")
    search.fill("dev")
    page.wait_for_timeout(50)
    texts = popup.locator(".cuttle-combo-option").all_inner_texts()
    assert any("dev" in t for t in texts), texts
    assert all("main" not in t for t in texts), texts
    popup.locator(".cuttle-combo-option").first.click()
    page.wait_for_timeout(150)
    posts = [r for r in api.requests if r[0] == "/api/git/branch"]
    assert posts, "expected a POST /api/git/branch"
    assert json.loads(posts[-1][2])["branch"] == "dev"
    assert not errors, errors


def test_project_modal_groups_server_only_branches(surface):
    page, api, errors = surface("chat_page.html")

    def handler(route):
        body = {
            "success": True,
            "data": [
                {"name": "main", "current": True, "remote": False},
                {"name": "main", "current": False, "remote": True},
                {"name": "dependabot/pip/x", "current": False, "remote": True},
            ],
            "current": "main",
        }
        route.fulfill(status=200, content_type="application/json", body=json.dumps(body))
    page.route("**/api/git/branches*", handler)
    page.locator(PROJECT_CHIP).first.click()
    page.locator(MODAL).wait_for(state="visible")
    page.wait_for_function(
        "() => { const s = document.querySelector('#chipConfigBranch');"
        " return s && !s.disabled && s.querySelector('optgroup'); }",
        timeout=4000,
    )
    page.locator('.cuttle-combo[data-for="chipConfigBranch"] .cuttle-combo-trigger').click()
    popup = page.locator('.cuttle-combo-popup')
    popup.locator(".cuttle-combo-group").wait_for(state="visible")
    assert popup.locator(".cuttle-combo-group").all_text_contents() == ["On the server only"]
    # The remote copy of a local branch is not listed twice.
    assert popup.locator(".cuttle-combo-option").all_inner_texts() == ["main ✓", "dependabot/pip/x"]
    muted = popup.locator(".cuttle-combo-option.is-muted")
    assert muted.all_inner_texts() == ["dependabot/pip/x"]
    muted.click()
    page.wait_for_timeout(150)
    posts = [r for r in api.requests if r[0] == "/api/git/branch"]
    assert posts and json.loads(posts[-1][2])["branch"] == "dependabot/pip/x"
    assert not errors, errors


def test_model_combobox_lazy_loads_with_infinite_scroll(surface):
    page, _api, errors = surface("chat_page.html")
    _route_opencode_models(page, 150)
    _add_agent_chip(page, "opencode")
    page.locator(AGENT_CHIP).first.click()
    page.locator(MODAL).wait_for(state="visible")
    page.wait_for_function(
        "() => { const s = document.querySelector('#chipConfigModel');"
        " return s && s.querySelectorAll('option').length >= 150; }",
        timeout=5000,
    )
    combo = page.locator('.cuttle-combo[data-for="chipConfigModel"]')
    combo.locator(".cuttle-combo-trigger").click()
    popup = page.locator('.cuttle-combo-popup')
    options = popup.locator(".cuttle-combo-option")
    page.wait_for_timeout(50)
    first_batch = options.count()
    # Only the first page is rendered, not the whole 150-row catalog.
    assert 0 < first_batch <= 60, first_batch
    assert first_batch < 150
    # Scrolling to the bottom appends the next page.
    popup.locator(".cuttle-combo-list").evaluate("el => { el.scrollTop = el.scrollHeight; }")
    page.wait_for_timeout(120)
    assert options.count() > first_batch
    assert not errors, errors


def _route_add_project(page, can_edit=True):
    """Owner access + register + a registry that grows after register."""
    state = {"registered": False}
    new_project = {"id": 42, "name": "Fresh", "path": "/work/Fresh"}

    def access(route):
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"success": True, "can_edit": can_edit}))

    def register(route):
        state["registered"] = True
        state["payload"] = json.loads(route.request.post_data or "{}")
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"success": True, "project_id": 42}))

    def projects(route):
        from .test_shared_diff_modal import PROJECT
        data = [PROJECT] + ([new_project] if state["registered"] else [])
        route.fulfill(status=200, content_type="application/json",
                      body=json.dumps({"success": True, "data": data}))

    page.route("**/api/projects/app/access", access)
    page.route("**/api/projects/register", register)
    page.route("**/api/projects", projects)
    # Owner access is asked once when the picker is composed (page load).
    page.reload()
    return state


def _open_project_modal(page):
    chip = page.locator(PROJECT_CHIP).first
    chip.wait_for(state="visible")
    chip.click()
    page.locator(MODAL).wait_for(state="visible")


def test_project_modal_add_project_registers_and_picks_it(surface):
    page, _api, errors = surface("chat_page.html")
    _route_branches(page)
    state = _route_add_project(page)
    _open_project_modal(page)
    modal = page.locator(MODAL)
    expect(modal.locator("#chipConfigBack")).to_be_hidden()
    modal.locator('[data-link-key="add-project"]').click()
    expect(modal.locator("#chipConfigTitle")).to_have_text("Add project")
    expect(modal.locator("#chipConfigBack")).to_be_visible()
    expect(modal.locator("#chipConfigDone")).to_be_hidden()
    # Back returns to the picker without registering anything.
    modal.locator("#chipConfigBack").click()
    expect(modal.locator("#chipConfigTitle")).to_have_text("Working project")
    expect(modal.locator("#chipConfigDone")).to_be_visible()
    modal.locator('[data-link-key="add-project"]').click()
    modal.locator("#chipConfigNewPath").fill("/work/Fresh/")
    # Name left empty: defaults to the folder name.
    modal.locator("#chipConfigRegister").click()
    expect(modal.locator("#chipConfigTitle")).to_have_text("Working project")
    assert state["payload"] == {"name": "Fresh", "path": "/work/Fresh/"}
    page.wait_for_function(
        "() => document.querySelector('#chipConfigProject')?.value === '42'", timeout=4000)
    assert not errors, errors


def test_project_modal_add_project_hidden_for_non_owner(surface):
    page, _api, errors = surface("chat_page.html")
    _route_branches(page)
    _route_add_project(page, can_edit=False)
    _open_project_modal(page)
    expect(page.locator('[data-link-key="add-project"]')).to_have_count(0)
    expect(page.locator(".chip-config-link", has_text="Project settings")).to_be_visible()
    assert not errors, errors


def test_settings_links_navigate_to_projects_and_agent_settings(surface):
    page, _api, errors = surface("chat_page.html")
    _route_branches(page)
    _route_add_project(page)
    page.route("**/projects_page.html*", lambda r: r.fulfill(status=200, body="<html></html>"))
    _open_project_modal(page)
    with page.expect_navigation(url="**/projects_page.html?project_id=*"):
        page.locator(".chip-config-link", has_text="Project settings").click()
    assert "project_id=" in page.url
    assert not errors, errors

    page2, _api2, errors2 = surface("chat_page.html")
    page2.route("**/settings_page.html*", lambda r: r.fulfill(status=200, body="<html></html>"))
    _add_cursor_chip(page2)
    page2.locator(AGENT_CHIP).first.click()
    page2.locator(MODAL).wait_for(state="visible")
    with page2.expect_navigation(url="**/settings_page.html?tab=agents"):
        page2.locator(".chip-config-link", has_text="Agent settings").click()
    assert not errors2, errors2

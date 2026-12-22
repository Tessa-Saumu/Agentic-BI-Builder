"""Browser tests of the workspace with deterministic data; skipped without Edge."""
import threading
import time
import uuid
import zipfile
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api", reason="playwright is not installed")
uvicorn = pytest.importorskip("uvicorn", reason="uvicorn is not installed")

from exploration.__main__ import build_service
from exploration.heuristics import fallback_proposer
from exploration.repository import SqliteExplorationRepository
from exploration.test_interpreter import keyword_caller
from exploration.web import create_app

expect = sync_api.expect
SALES = (b"order_id,order_date,region,quantity,unit_price\n"
         b"A,2026-01-05,north,2,10\nA,2026-01-05,north,1,20\n"
         b"B,2026-02-01,south,3,10\nC,2026-03-02,south,1,100\n")


@pytest.fixture(scope="module")
def browser():
    with sync_api.sync_playwright() as play:
        try:
            instance = play.chromium.launch(channel="msedge")
        except sync_api.Error as exc:
            pytest.skip(f"Microsoft Edge is not available: {exc.message.splitlines()[0]}")
        yield instance
        instance.close()


@pytest.fixture
def server(tmp_path):
    config = uvicorn.Config(create_app(build_service(tmp_path, fallback_proposer, keyword_caller)),
                            host="127.0.0.1", port=0, log_level="warning")
    running = uvicorn.Server(config)
    thread = threading.Thread(target=running.run, daemon=True)
    thread.start()
    while not running.started:
        time.sleep(0.05)
    port = running.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}", SqliteExplorationRepository(tmp_path / "exploration.db")
    running.should_exit = True
    thread.join(timeout=10)


@pytest.fixture
def page(browser, server, tmp_path):
    context = browser.new_context(viewport={"width": 1280, "height": 800})
    tab = context.new_page()
    tab.errors = []
    tab.on("pageerror", lambda error: tab.errors.append(str(error)))
    tab.goto(server[0])
    yield tab
    assert not tab.errors
    context.close()


def upload(page, tmp_path, content=SALES, name="sales.csv"):
    path = tmp_path / name
    path.write_bytes(content)
    page.set_input_files("#file", str(path))
    page.click("#upload button")


def add_child(repo, session_id, title):
    session = repo.get_session(session_id)
    root = session.analyses[0]
    child = root.model_copy(update={"analysis_id": uuid.uuid4().hex,
                                    "parent_id": root.analysis_id})
    repo.add_analysis(session_id, child, title, request_id=uuid.uuid4().hex,
                      expected_revision=session.revision)
    return child.analysis_id


def current(page):
    return page.locator('#tree [aria-current="true"]')


def test_upload_renders_chart_table_and_details_matching_the_result(page, tmp_path):
    upload(page, tmp_path)
    expect(page.locator("#tree button").first).to_be_visible()
    page.click("#tree button >> text=Revenue by month")
    expect(page.locator("h1")).to_have_text("Revenue by month")
    expect(page.locator("main svg circle")).to_have_count(3)
    expect(page.locator("main tbody td:nth-child(2)")).to_have_text(["40", "30", "100"])
    page.click("summary")
    expect(page.locator("details")).to_contain_text("sum(data.quantity * data.unit_price)")


def test_siblings_rename_pin_and_reload(page, server, tmp_path):
    upload(page, tmp_path)
    expect(current(page)).to_be_visible()
    session_id = page.url.split("#")[1]
    add_child(server[1], session_id, "First branch")
    add_child(server[1], session_id, "Second branch")
    page.reload()
    page.click("#tree button >> text=First branch")
    expect(page.locator("h1")).to_have_text("First branch")
    page.click("#tree button >> text=Second branch")
    expect(page.locator("h1")).to_have_text("Second branch")
    page.fill('[aria-label="New title"]', "Renamed")
    page.keyboard.press("Enter")
    expect(page.locator("h1")).to_have_text("Renamed")
    page.click("text=Pin")
    expect(current(page)).to_have_text("★ Renamed (saved)")
    page.reload()
    expect(current(page)).to_have_text("★ Renamed (saved)")
    page.click("button:text-is('Unpin')")
    expect(current(page)).to_have_text("Renamed")


def test_late_response_failed_request_and_bad_upload_keep_the_view(page, tmp_path):
    upload(page, tmp_path)
    expect(page.locator("#tree button").nth(1)).to_be_visible()
    buttons = page.locator("#tree button")
    slow, fast = (buttons.nth(i).get_attribute("data-id") for i in (0, 1))
    held = []
    page.route(f"**/analyses/{slow}", lambda route: held.append(route))
    buttons.nth(0).click()
    buttons.nth(1).focus()
    page.keyboard.press("Enter")
    title = buttons.nth(1).inner_text()
    expect(page.locator("h1")).to_have_text(title)
    held[0].continue_()
    page.wait_for_load_state("networkidle")
    expect(page.locator("h1")).to_have_text(title)
    assert current(page).get_attribute("data-id") == fast
    page.fill("#message", "by region")
    page.click("#ask button")
    expect(page.locator("#messages li")).to_contain_text("What would you like to change?")
    upload(page, tmp_path, b"x", "bad.csv.txt")
    expect(page.locator("#status")).to_have_class("error")
    expect(page.locator("h1")).to_have_text(title)


def test_no_analysis_state(page, tmp_path):
    upload(page, tmp_path, b"a,b\n", "empty.csv")
    expect(page.locator("#status")).to_contain_text("no rows")


def test_reduced_display_is_labelled(page, tmp_path):
    def reduce(route):
        response = route.fetch()
        view = response.json()
        view["spec"]["reduction"].update(shown_rows=2, method="head")
        route.fulfill(response=response, json=view)

    page.route("**/analyses/*", reduce)
    upload(page, tmp_path)
    page.click("#tree button >> text=Revenue by month")
    expect(page.locator("#reduction")).to_have_text(
        "Showing the first 2 of 3 rows. Calculations use all rows.")
    expect(page.locator("main tbody tr")).to_have_count(2)


def test_follow_up_opens_the_child_and_explains_other_outcomes(page, tmp_path):
    upload(page, tmp_path)
    page.click("#tree button >> text=Revenue by month")
    expect(page.locator("h1")).to_have_text("Revenue by month")
    page.fill("#message", "as a table")
    page.click("#ask button")
    expect(page.locator("h1")).to_have_text("as a table")
    expect(current(page)).to_contain_text("as a table")
    page.fill("#message", "do something")
    page.click("#ask button")
    expect(page.locator("#messages li").last).to_contain_text("What would you like to change?")
    expect(page.locator("h1")).to_have_text("as a table")



def test_relationships_are_confirmed_with_the_keyboard(page, tmp_path, server):
    fixture = Path(__file__).parent / "fixtures" / "relational"
    page.set_input_files("#file", [str(p) for p in sorted(fixture.glob("*.csv"))])
    page.click("#upload button")
    panel = page.locator("#relationships")
    expect(panel).to_contain_text("Relationships (version 1)", timeout=20000)
    link = "orders.customer_id->customers.customer_id"
    button = panel.get_by_role("button", name=f"Confirm {link}")
    button.focus()
    page.keyboard.press("Enter")
    expect(panel).to_contain_text("Relationships (version 2)")
    expect(panel).to_contain_text(f"{link} (many to one, confirmed)")
    expect(button).to_be_focused()


def test_comparison_and_anomalies_are_drawn_with_legend_and_text(page, tmp_path):
    rows = "".join(
        f"U{m},2026-{m:02d}-01,United Kingdom,1,{uk}\nG{m},2026-{m:02d}-02,Germany,1,{de}\n"
        for m, uk, de in zip(range(1, 7), (10, 12, 14, 16, 18, 100), (20, 22, 20, 22, 20, 22)))
    upload(page, tmp_path, b"order_id,order_date,country,quantity,unit_price\n" + rows.encode())
    page.click("#tree button >> text=Revenue by month")
    for message in ("only the UK", "compare with Germany", "find anomalies"):
        page.fill("#message", message)
        page.click("#ask button")
        expect(page.locator("h1")).to_have_text(message)
    expect(page.locator("figure")).to_have_count(1)
    expect(page.locator("figure p")).to_contain_text("Germany")
    expect(page.locator("figure circle.anomaly")).to_have_count(1)
    expect(page.locator("#anomalies")).to_contain_text("United Kingdom 2026-06: high")
    expect(page.locator("#interpretation")).to_contain_text("Germany: 0 anomalies")
    expect(page.locator("#statistics")).to_contain_text("United Kingdom median: 15")
    expect(page.locator("#warnings")).to_contain_text("Seasonality")
    expect(page.locator("main th", has_text="absolute change")).to_have_count(1)
    page.fill("#message", "show the trend")
    page.click("#ask button")
    expect(page.locator("h1")).to_have_text("show the trend")
    expect(page.locator("#statistics")).to_contain_text("United Kingdom slope: 13.4285")
    expect(page.locator("#interpretation")).to_contain_text("Germany: increasing")


def test_saved_panel_orders_selects_exports_and_unpins(page, server, tmp_path):
    upload(page, tmp_path)
    current(page).wait_for()
    repo = server[1]
    sid = page.url.split("#")[1]
    ids = [add_child(repo, sid, title) for title in ("First", "Second")]
    for analysis_id in ids:
        repo.pin(sid, analysis_id)
    page.reload()
    panel = page.locator("#saved")
    panel.get_by_role("button", name="Up Second").click()
    panel.get_by_label("Export First").check()
    panel.get_by_label("Export Second").check()
    panel.get_by_role("button", name="Export selected").click()
    panel.get_by_role("link", name="Export specification for 2 analyses").wait_for()
    with page.expect_download() as download:
        panel.get_by_role("link", name="Download Power BI project (.zip)").click()
    assert zipfile.is_zipfile(download.value.path())
    spec_url = panel.get_by_role("link", name="Export specification").get_attribute("href")
    spec = page.request.get(server[0] + spec_url).json()
    assert [i["title"] for i in spec["items"]] == ["Second", "First"]
    panel.get_by_role("button", name="Open First").click()
    page.locator("#analysis h1", has_text="First").wait_for()
    panel.get_by_role("button", name="Remove First").click()
    panel.get_by_label("Export First").wait_for(state="detached")
    assert len(repo.get_session(sid).analyses) >= 3


def test_redraw_during_a_click_does_not_swallow_it(page, server, tmp_path):
    upload(page, tmp_path)
    expect(current(page)).to_be_visible()
    held = []
    page.route("**/select", lambda route: held.append(route))
    buttons = page.locator("#tree button")
    buttons.nth(1).click()
    target = buttons.nth(0)
    title = target.inner_text()
    box = target.bounding_box()
    page.mouse.move(box["x"] + 5, box["y"] + 5)
    page.mouse.down()
    with page.expect_response("**/select"):
        held[0].continue_()
    page.wait_for_timeout(200)  # let the response redraw
    page.unroute("**/select")
    page.mouse.up()
    expect(page.locator("h1")).to_have_text(title)


def test_failed_follow_up_offers_retry_with_a_new_request(page, tmp_path):
    upload(page, tmp_path)
    expect(current(page)).to_be_visible()
    sent, held = [], []

    def hold(route):
        sent.append(route.request.post_data_json["request_id"])
        held.append(route)

    page.route("**/transitions", hold)
    page.fill("#message", "by region")
    page.click("#ask button")
    expect(page.locator("#messages li")).to_contain_text("running (")
    expect(page.locator("#ask button")).to_be_disabled()
    held[0].fulfill(status=500, json={"error": {"message": "The operation failed."}})
    page.click("#messages button >> text=Retry")
    expect(page.locator("#messages li")).to_contain_text("running (")
    page.wait_for_timeout(100)
    held[1].continue_()
    expect(page.locator("#messages li")).not_to_contain_text("running")
    assert len(set(sent)) == 2


def test_export_cannot_be_submitted_twice_while_running(page, tmp_path):
    upload(page, tmp_path)
    page.click("button:text-is('Pin')")
    page.check("#saved input[type=checkbox]")
    held = []
    page.route("**/exports", lambda route: held.append(route))
    page.click("#export button")
    expect(page.locator("#export button")).to_be_disabled()
    held[0].continue_()
    expect(page.locator("#export button")).to_be_enabled()
    assert len(held) == 1

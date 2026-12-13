"""'Anytime Tony is sharing the post on X ... he's not able to click on Post.' X's share link now opens its compose
pop-up OVER the home timeline. The timeline's own empty "What's happening?" box (Post greyed out) and the side menu's
"Post" link come before the pop-up in the page, so Tony pressed those, not the pop-up's Post. Now he presses the Post
button of the box that holds this post, and reads only the pop-up and X's notices afterwards, never other people's
posts on the timeline. Run in a real browser against a page laid out like X's."""
import pytest

from jarvis.integrations import browser as br

URL = "https://storyhubentertainment.blogspot.com/2026/12/2025-in-review-controversies-that.html"
TEXT = ("From festival scandals to regulatory heat, we look back at the moments that sparked the biggest debates in "
        "Ghana’s entertainment industry this year.")

X_LIKE = r"""<!doctype html><html><head><meta charset="utf-8"><title>X</title><style>
body { margin: 0; font-family: sans-serif; }
header { position: fixed; left: 0; top: 0; width: 90px; }
main { margin-left: 110px; width: 600px; }
.mask { position: fixed; inset: 0; background: rgba(0, 0, 0, .4); display: flex; justify-content: center; }
.modal { background: #fff; width: 560px; margin-top: 40px; padding: 16px; height: 220px; }
[data-testid="toast"] { position: fixed; bottom: 10px; left: 200px; }
</style></head><body>
<div id="react-root">
  <div class="app">
    <header role="banner">
      <a href="/home" data-testid="AppTabBar_Home_Link" aria-label="Home">Home</a>
      <a href="/compose/post" role="link" data-testid="SideNav_NewTweet_Button" aria-label="Post">Post</a>
      <div role="button" data-testid="SideNav_AccountSwitcher_Button">Story Hub</div>
    </header>
    <main role="main"><div data-testid="primaryColumn">
      <div class="inline">
        <div data-testid="tweetTextarea_0"><div role="textbox" contenteditable="true" aria-label="Post text"></div></div>
        <button role="button" data-testid="tweetButtonInline" disabled aria-disabled="true">Post</button>
      </div>
      <div data-testid="cellInnerDiv"><article>NBA: Cedric Coward posted a career-high. __TIMELINE__</article></div>
    </div></main>
  </div>
  <div id="layers"></div>
</div>
<script>
window.__posted = null; window.__pressed = [];
const answer = "__ANSWER__";
document.querySelector('[data-testid="SideNav_NewTweet_Button"]').addEventListener('click', e => {
  e.preventDefault(); window.__pressed.push('side menu'); history.pushState({}, '', '/compose/post');
});
document.querySelector('[data-testid="tweetButtonInline"]').addEventListener('click', () => window.__pressed.push('timeline'));
const q = new URLSearchParams(location.search);
if (location.pathname.startsWith('/intent/')) {     // X turns its share link into the compose pop-up
  history.replaceState({}, '', '/compose/post?original_referer=' + encodeURIComponent(q.get('url')) +
                       '&text=' + encodeURIComponent(q.get('text')) + '&url=' + encodeURIComponent(q.get('url')));
  setTimeout(() => {
    const layers = document.getElementById('layers');
    layers.innerHTML = '<div class="mask"><div class="modal" role="dialog" aria-modal="true">' +
      '<button aria-label="Close">x</button><button>Drafts</button>' +
      '<div data-testid="tweetTextarea_0"><div role="textbox" contenteditable="true"></div></div>' +
      '<button aria-label="Add post">+</button><button role="button" data-testid="tweetButton">Post</button></div></div>';
    const box = layers.querySelector('[role="textbox"]');
    box.innerText = q.get('text') + ' ' + q.get('url');
    layers.querySelector('[data-testid="tweetButton"]').addEventListener('click', () => {
      window.__pressed.push('pop-up');
      if (answer === 'automated') {
        layers.insertAdjacentHTML('beforeend', '<div role="alert" data-testid="toast">This request looks like it ' +
          'might be automated. To protect our users from spam and other malicious activity, we can\'t complete this ' +
          'action right now. Please try again later.</div>');
        return;
      }
      window.__posted = box.innerText;
      layers.innerHTML = '<div role="alert" data-testid="toast">Your post was sent.</div>';
      history.pushState({}, '', '/home');
    });
  }, 400);
}
</script></body></html>"""


@pytest.fixture(scope="module")
def chromium():
    sync_api = pytest.importorskip("playwright.sync_api")
    pw = sync_api.sync_playwright().start()
    browser = None
    for how in ({}, {"channel": "chrome"}, {"channel": "msedge"}):
        try:
            browser = pw.chromium.launch(**how)
            break
        except Exception:
            continue
    if browser is None:
        pw.stop()
        pytest.skip("no Chromium-based browser to run X's page in")
    yield browser
    browser.close()
    pw.stop()


def x_page(chromium, answer="post", timeline=""):
    page = chromium.new_page(viewport={"width": 1280, "height": 800})
    html = X_LIKE.replace("__ANSWER__", answer).replace("__TIMELINE__", timeline)
    page.route("https://x.com/**", lambda route: route.fulfill(status=200, content_type="text/html", body=html))
    return page


def test_the_pop_ups_post_button_is_pressed_not_the_timelines(chromium):
    page = x_page(chromium)
    try:
        r = br.op_share(page, "x", URL, TEXT)
        assert r["status"] == "posted", r
        assert page.evaluate("window.__pressed") == ["pop-up"]          # never the side menu or the empty box
        assert URL in page.evaluate("window.__posted")
    finally:
        page.close()


def test_xs_refusal_is_read_from_its_notice_not_from_posts_on_the_timeline(chromium):
    # the timeline has "posted" and "limit" in other people's posts; X's real answer is its notice
    page = x_page(chromium, answer="automated", timeline="Fans hit the limit as tickets posted online sold out.")
    try:
        r = br.op_share(page, "x", URL, TEXT)
        assert r["status"] == "failed" and "might be automated" in r["detail"], r
        assert page.evaluate("window.__posted") is None
    finally:
        page.close()


def test_words_like_sign_up_now_in_a_post_dont_mean_signed_out(chromium):
    page = x_page(chromium, timeline="Big concert this weekend. Sign up now for early tickets!")
    try:
        assert br.op_share(page, "x", URL, TEXT)["status"] == "posted"
    finally:
        page.close()

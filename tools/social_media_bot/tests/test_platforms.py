"""Tests for the multi-platform adapter registry and generic flows."""

import re
import sys
import logging
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import humanize  # noqa: E402

# Typing must be instant in tests: the delays are exercised separately. The
# profile is restored after this module so other test modules see the default.
_ORIGINAL_TYPING_PROFILE = humanize.PROFILE


def setUpModule():
    humanize.set_profile(humanize.TypingProfile((0.0, 0.0), (0.0, 0.0)))


def tearDownModule():
    humanize.set_profile(_ORIGINAL_TYPING_PROFILE)

import platforms.base as base  # noqa: E402
import platforms.facebook as facebook_adapter  # noqa: E402
from errors import PlatformActionNotSupported  # noqa: E402
from models import (  # noqa: E402
    STATUS_ALREADY_FOLLOWING,
    STATUS_COMMENTED,
    STATUS_FOLLOWED,
    STATUS_LIKED,
    STATUS_POSTED,
    STATUS_REPLIED,
    STATUS_REPORTED,
    STATUS_SAVED,
)
from platforms import default_platforms, platform_catalog  # noqa: E402
from platforms.instagram import InstagramPlatform  # noqa: E402
from platforms.threads import ThreadsPlatform  # noqa: E402
from platforms.tiktok import TikTokPlatform  # noqa: E402
from platforms.x import XPlatform  # noqa: E402


class FakeElement:
    def __init__(
        self,
        text="",
        content_desc="",
        class_name="android.widget.TextView",
        resource_id="",
        displayed=True,
        on_click=None,
    ):
        self.on_click = on_click
        self.text = text
        self.content_desc = content_desc
        self.class_name = class_name
        self.resource_id = resource_id
        self.displayed = displayed
        self.clicked = 0

    def click(self):
        self.clicked += 1
        if self.on_click is not None:
            self.on_click(self)

    def clear(self):
        self.text = ""

    def send_keys(self, value):
        self.text += value

    def is_displayed(self):
        return self.displayed

    def get_attribute(self, name):
        return {
            "text": self.text,
            "content-desc": self.content_desc,
            "class": self.class_name,
            "resource-id": self.resource_id,
        }.get(name)


def _match_uiautomator(element, selector):
    for pattern in ("textContains", "descriptionContains", "text"):
        match = re.search(rf'{pattern}\("((?:[^"\\]|\\.)*)"\)', selector)
        if match is None:
            continue
        needle = match.group(1).replace('\\"', '"').replace("\\\\", "\\")
        if pattern == "text":
            return element.text == needle
        if pattern == "descriptionContains":
            return needle in element.content_desc
        return needle in element.text
    return False


def _match_xpath_all_descriptions(value, element):
    """Evaluate Appium's ``//*[contains(translate(...), "a") and ...]`` form.

    Returns ``None`` when *value* is not that shape so the caller can fall back
    to the loose token matching used by the other XPath locators.
    """
    if " and " not in value or "translate(@content-desc" not in value:
        return None
    fragments = re.findall(
        r"contains\(translate\(@content-desc,\s*'[A-Z]+',\s*'[a-z]+'\),"
        r'\s*"([^"]*)"\)',
        value,
    )
    if not fragments:
        return None
    desc = (element.content_desc or "").lower()
    return all(fragment.lower() in desc for fragment in fragments)


def _post_comment(driver, editor):
    """What the app does on send: empty the box, list the comment."""
    text = editor.text
    editor.text = ""
    driver.elements.append(FakeElement(content_desc=f"me mengatakan {text}"))


class FakeDriver:
    def __init__(self, elements, app_state=4):
        self.elements = list(elements)
        self.app_state = app_state
        self.activated = []
        self.keycodes = []
        self.keyboard_hidden = 0
        self.scripts = []

    def activate_app(self, package):
        self.activated.append(package)

    def query_app_state(self, package):
        return self.app_state

    def press_keycode(self, keycode):
        self.keycodes.append(keycode)

    def hide_keyboard(self):
        self.keyboard_hidden += 1

    def execute_script(self, script, args=None):
        self.scripts.append((script, args))
        return None

    def find_elements(self, by, value):
        return [
            element
            for element in self.elements
            if self._matches(element, by, value)
        ]

    @classmethod
    def _matches(cls, element, by, value):
        if by == "accessibility id":
            return value in (element.content_desc, element.text)
        if by == "class name":
            return element.class_name == value
        if by == "id":
            return element.resource_id == value
        if by == "xpath":
            all_descriptions = _match_xpath_all_descriptions(value, element)
            if all_descriptions is not None:
                return all_descriptions
            tokens = [
                first or second
                for first, second in re.findall(
                    r'"([^"]*)"|\'([^\']*)\'', value
                )
            ]
            return any(
                token in (element.text, element.content_desc)
                for token in tokens
            )
        if by == "-android uiautomator":
            return _match_uiautomator(element, value)
        return False


def build_follow_elements(username="target.account", following_text=None):
    entry = FakeElement(text="Search", content_desc="Search")
    box = FakeElement(
        class_name="android.widget.EditText",
        resource_id="com.example:id/search_edit_text",
    )
    profile = FakeElement(text=username)
    elements = [entry, box, profile]
    refs = {"entry": entry, "box": box, "profile": profile}
    if following_text is not None:
        following = FakeElement(text=following_text, content_desc=following_text)
        elements.append(following)
        refs["following"] = following
        refs["follow"] = None
    else:
        follow = FakeElement(text="Follow", content_desc="Follow")
        elements.append(follow)
        refs["following"] = None
        refs["follow"] = follow
    return elements, refs


def build_instagram_follow(
    username="target.account",
    opened_title=None,
    button_label="Ikuti",
    after_follow="Mengikuti",
):
    """Instagram follow screens as seen on a phone, revealed step by step."""
    ig = "com.instagram.android:id/"
    suggested = FakeElement(  # home feed suggestion: must never be tapped
        text="Ikuti", content_desc="Ikuti someone",
        resource_id=ig + "inline_follow_button",
    )
    tab = FakeElement(content_desc="Cara dan Jelajahi", resource_id=ig + "search_tab")
    bar = FakeElement(
        text="Cari", content_desc="Cari", class_name="android.widget.Button",
        resource_id=ig + "action_bar_search_edit_text", displayed=False,
    )
    keyword = FakeElement(
        text=username, resource_id=ig + "row_search_keyword_title", displayed=False
    )
    lookalike = FakeElement(
        text=username + "_official",
        resource_id=ig + "row_search_user_username", displayed=False,
    )
    row = FakeElement(
        text=username, resource_id=ig + "row_search_user_username", displayed=False
    )
    title = FakeElement(
        text=opened_title or username, resource_id=ig + "action_bar_title",
        displayed=False,
    )
    button = FakeElement(
        text=button_label, content_desc=f"{button_label} Someone",
        resource_id=ig + "profile_header_follow_button", displayed=False,
    )

    def show(*elements):
        for element in elements:
            element.displayed = True

    def open_box(e):
        e.class_name = "android.widget.EditText"
        e.text = ""

    def open_profile(e):
        for element in (suggested, keyword, lookalike, row):
            element.displayed = False
        show(title, button)

    tab.on_click = lambda e: (show(bar), setattr(suggested, "displayed", False))
    bar.on_click = open_box
    original_keys = FakeElement.send_keys

    def typed(e, value):
        original_keys(e, value)
        show(keyword, lookalike, row)

    bar.send_keys = typed.__get__(bar)
    row.on_click = open_profile
    if after_follow:
        button.on_click = lambda e: setattr(e, "text", after_follow)
    elements = [suggested, tab, bar, keyword, lookalike, row, title, button]
    refs = {
        "suggested": suggested, "keyword": keyword, "lookalike": lookalike,
        "row": row, "button": button, "box": bar,
    }
    return elements, refs


def build_post_elements(composer_text="Compose", submit_text="Post"):
    composer = FakeElement(text=composer_text, content_desc=composer_text)
    editor = FakeElement(class_name="android.widget.EditText")
    submit = FakeElement(text=submit_text, content_desc=submit_text)
    return [composer, editor, submit], {
        "composer": composer,
        "editor": editor,
        "submit": submit,
    }


def build_comment_elements(comment_text="Comment", send_text="Post"):
    button = FakeElement(text=comment_text, content_desc=comment_text)
    editor = FakeElement(class_name="android.widget.EditText")
    send = FakeElement(text=send_text, content_desc=send_text)
    return [button, editor, send], {
        "button": button,
        "editor": editor,
        "send": send,
    }


class GoHomeTests(unittest.TestCase):
    """The dashboard sends every action's phone back to the home feed."""

    def test_facebook_go_home_restarts_the_launcher_on_a_fresh_task(self):
        from types import SimpleNamespace

        calls = []
        driver = SimpleNamespace(
            execute_script=lambda script, args=None: calls.append((script, args)),
            query_app_state=lambda package: 4,
        )

        self.assertTrue(facebook_adapter.FacebookPlatform().go_home(driver))
        script, args = calls[0]
        self.assertEqual(script, "mobile: startActivity")
        self.assertEqual(args["component"], "com.facebook.katana/.LoginActivity")
        self.assertEqual(args["flags"], "0x10008000")
        self.assertEqual(len(calls), 1)  # no fb://feed needed

    def test_facebook_go_home_falls_back_to_the_feed_deep_link(self):
        from types import SimpleNamespace

        calls = []

        def execute(script, args=None):
            calls.append((script, args))
            if script == "mobile: startActivity":
                raise Exception("Activity not found")

        driver = SimpleNamespace(execute_script=execute, query_app_state=lambda package: 4)

        self.assertTrue(facebook_adapter.FacebookPlatform().go_home(driver))
        self.assertEqual(calls[1][0], "mobile: deepLink")
        self.assertEqual(calls[1][1]["url"], "fb://feed")

    def test_go_home_falls_back_to_activate_app(self):
        from types import SimpleNamespace

        class NoLinks(base.PlatformAdapter):
            info = base.PlatformInfo("nolinks", "NoLinks", "com.example.app", {})

        activated = []
        driver = SimpleNamespace(activate_app=activated.append)

        self.assertTrue(NoLinks().go_home(driver))
        self.assertEqual(activated, ["com.example.app"])

    def test_go_home_never_raises(self):
        from types import SimpleNamespace

        def boom(*args, **kwargs):
            raise RuntimeError("appium is gone")

        driver = SimpleNamespace(execute_script=boom, activate_app=boom)

        self.assertFalse(facebook_adapter.FacebookPlatform().go_home(driver))

    def test_every_platform_declares_a_home_link(self):
        for key, adapter in default_platforms().items():
            with self.subTest(platform=key):
                self.assertTrue(adapter.home_links)


class PlatformRegistryTests(unittest.TestCase):
    def test_registry_contains_five_networks_with_expected_packages(self):
        adapters = default_platforms()

        self.assertEqual(
            sorted(adapters),
            ["facebook", "instagram", "threads", "tiktok", "x"],
        )
        self.assertEqual(
            adapters["instagram"].info.package, "com.instagram.android"
        )
        self.assertEqual(
            adapters["threads"].info.package, "com.instagram.barcelona"
        )
        self.assertEqual(adapters["x"].info.package, "com.twitter.android")
        self.assertEqual(
            adapters["tiktok"].info.package, "com.zhiliaoapp.musically"
        )

    def test_capability_matrix(self):
        adapters = default_platforms()

        self.assertTrue(adapters["facebook"].supports("post"))
        self.assertFalse(adapters["instagram"].supports("post"))
        self.assertTrue(adapters["threads"].supports("post"))
        self.assertTrue(adapters["x"].supports("post"))
        self.assertFalse(adapters["tiktok"].supports("post"))
        for adapter in adapters.values():
            self.assertTrue(adapter.supports("follow"))
            self.assertTrue(adapter.supports("comment"))
            self.assertTrue(adapter.supports("like"))
            self.assertTrue(adapter.supports("save"))
            # "reply" bukan aksi terpisah lagi: balasan = komentar.
            self.assertFalse(adapter.supports("reply"))

    def test_catalog_exposes_actions_for_the_dashboard(self):
        catalog = {item["key"]: item for item in platform_catalog()}

        self.assertEqual(len(catalog), 5)
        self.assertEqual(
            sorted(catalog["instagram"]["actions"]),
            ["comment", "follow", "like", "save", "switch"],
        )
        self.assertEqual(
            sorted(catalog["x"]["actions"]),
            ["comment", "follow", "like", "post", "save"],
        )
        self.assertIn("report", catalog["facebook"]["actions"])
        self.assertNotIn("report", catalog["instagram"]["actions"])
        self.assertTrue(catalog["threads"]["notes"])

    def test_facebook_adapter_delegates_to_legacy_functions(self):
        adapter = facebook_adapter.FacebookPlatform()
        with mock.patch.object(
            facebook_adapter.facebook_actions,
            "follow_user",
            return_value="followed",
        ) as legacy:
            result = adapter.follow_user(object(), "target.account")

        self.assertEqual(result, "followed")
        legacy.assert_called_once()

    def test_facebook_adapter_delegates_reply_post(self):
        adapter = facebook_adapter.FacebookPlatform()
        sentinel = mock.Mock(status=STATUS_REPLIED)
        with mock.patch.object(
            facebook_adapter.facebook_actions,
            "reply_to_post",
            return_value=sentinel,
        ) as legacy:
            result = adapter.reply_to_post(
                object(), "https://www.facebook.com/photo/?fbid=1", "Halo"
            )

        self.assertIs(result, sentinel)
        legacy.assert_called_once()
        args, _kwargs = legacy.call_args
        self.assertEqual(args[1], "https://www.facebook.com/photo/?fbid=1")
        self.assertEqual(args[2], "Halo")

    def test_facebook_adapter_delegates_report_post(self):
        adapter = facebook_adapter.FacebookPlatform()
        sentinel = mock.Mock(status=STATUS_REPORTED)
        with mock.patch.object(
            facebook_adapter.facebook_actions,
            "report_post",
            return_value=sentinel,
        ) as legacy:
            result = adapter.report_post(
                object(), "https://www.facebook.com/example/posts/1", "spam"
            )

        self.assertIs(result, sentinel)
        legacy.assert_called_once()
        args, kwargs = legacy.call_args
        self.assertEqual(args[1], "https://www.facebook.com/example/posts/1")
        self.assertEqual(args[2], "spam")


_ORIGINAL_BASE_CHOOSER_WAIT = None


def setUpModule():
    global _ORIGINAL_BASE_CHOOSER_WAIT
    _ORIGINAL_BASE_CHOOSER_WAIT = base.CHOOSER_WAIT_SECONDS
    # Fake drivers never show the chooser; do not wait for it in every test.
    base.CHOOSER_WAIT_SECONDS = 0.0


def tearDownModule():
    base.CHOOSER_WAIT_SECONDS = _ORIGINAL_BASE_CHOOSER_WAIT


class BaseSessionLostTests(unittest.TestCase):
    def test_dead_session_is_reported_instead_of_a_url_error(self):
        import errors

        driver = FakeDriver([])

        def dead(script, args=None):
            raise Exception("invalid session id")

        driver.execute_script = dead

        with self.assertRaises(errors.SessionLostError):
            base.open_url(driver, "https://www.facebook.com/x", "com.facebook.katana", logging.getLogger("t"))


class LinkActivityTests(unittest.TestCase):
    def test_facebook_links_open_in_its_link_handler_with_a_fresh_task(self):
        driver = FakeDriver([])

        base.open_url(
            driver, "https://www.facebook.com/reel/1", "com.facebook.katana",
            logging.getLogger("t"), "Facebook", facebook_adapter.FacebookPlatform.link_activity,
        )

        script, args = driver.scripts[0]
        self.assertEqual(script, "mobile: startActivity")
        self.assertEqual(args["component"], "com.facebook.katana/.IntentUriHandler")
        self.assertNotIn("intent", args)  # would make `am` drop the URL
        self.assertEqual(args["uri"], "https://www.facebook.com/reel/1")
        self.assertEqual(args["flags"], "0x10008000")  # NEW_TASK | CLEAR_TASK
        self.assertEqual(len(driver.scripts), 1)

    def test_failed_link_handler_falls_back_to_the_deep_link(self):
        driver = FakeDriver([])
        real = driver.execute_script

        def flaky(script, args=None):
            if script == "mobile: startActivity" and "component" in (args or {}):
                driver.scripts.append((script, args))
                raise Exception("Activity not found")
            return real(script, args)

        driver.execute_script = flaky

        base.open_url(
            driver, "https://www.facebook.com/reel/1", "com.facebook.katana",
            logging.getLogger("t"), "Facebook", ".IntentUriHandler",
        )

        self.assertEqual([name for name, _ in driver.scripts][:2], ["mobile: startActivity", "mobile: deepLink"])


class AppChooserTests(unittest.TestCase):
    def test_once_button_confirms_the_app(self):
        driver = FakeDriver([])
        title = FakeElement(text="Buka dengan")

        class Once(FakeElement):
            def click(self):
                self.clicked += 1
                driver.elements[:] = []

        driver.elements = [title, Once(text="Sekali ini saja")]
        opened = base.dismiss_app_chooser(
            driver, logging.getLogger("t"), "Facebook", timeout=0.1
        )

        self.assertTrue(opened)
        self.assertEqual(driver.elements, [])

    def test_disabled_just_once_button_is_enabled_by_picking_the_app_first(self):
        driver = FakeDriver([])
        title = FakeElement(text="Buka dengan")

        class OnceButton(FakeElement):
            enabled_now = False

            def get_attribute(self, name):
                if name == "enabled":
                    return "true" if self.enabled_now else "false"
                return super().get_attribute(name)

            def click(self):
                self.clicked += 1
                if self.enabled_now:
                    driver.elements[:] = []

        once = OnceButton(text="Sekali ini saja")

        class Entry(FakeElement):
            def click(self):
                self.clicked += 1
                once.enabled_now = True

        entry = Entry(text="Facebook")
        driver.elements = [title, entry, once]

        with mock.patch.object(base.time, "sleep"):
            self.assertTrue(base.dismiss_app_chooser(driver, logging.getLogger("t"), "Facebook", timeout=0.1))

        self.assertEqual(entry.clicked, 1)
        self.assertEqual(once.clicked, 1)

    def test_no_chooser_returns_false(self):
        driver = FakeDriver([])

        self.assertFalse(
            base.dismiss_app_chooser(driver, logging.getLogger("t"), "Facebook", timeout=0)
        )

    def test_never_taps_always_option(self):
        driver = FakeDriver([])
        title = FakeElement(text="Buka dengan")
        always = FakeElement(text="Selalu")
        driver.elements = [title, always]

        with self.assertRaises(base.PlatformAutomationError):
            base.dismiss_app_chooser(driver, logging.getLogger("t"), "Facebook", timeout=0)
        self.assertEqual(always.clicked, 0)
        self.assertEqual(driver.keycodes, [4])

    def test_open_url_resolves_chooser_for_the_app_label(self):
        driver = FakeDriver([])
        title = FakeElement(text="Buka dengan")

        class Once(FakeElement):
            def click(self):
                self.clicked += 1
                driver.elements[:] = []

        driver.elements = [title, Once(text="Sekali ini saja")]
        with mock.patch.object(base, "CHOOSER_WAIT_SECONDS", 0.1):
            base.open_url(driver, "https://www.facebook.com/x", "com.facebook.katana",
                          logging.getLogger("t"), "Facebook")

        self.assertEqual(driver.scripts[0][0], "mobile: deepLink")
        self.assertEqual(driver.elements, [])


class PlatformFlowTests(unittest.TestCase):
    def setUp(self):
        sleep_patcher = mock.patch.object(base.time, "sleep")
        self.sleep = sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)

    def test_instagram_follow_user(self):
        elements, refs = build_instagram_follow("s3_marketing_ai")
        driver = FakeDriver(elements)

        result = InstagramPlatform().follow_user(
            driver, "@s3_marketing_ai", delay_range=(0, 0), timeout=0.1
        )

        self.assertEqual(result.status, STATUS_FOLLOWED)
        self.assertEqual(result.username, "s3_marketing_ai")
        self.assertEqual(driver.activated, ["com.instagram.android"])
        self.assertEqual(refs["box"].text, "s3_marketing_ai")
        # The account row, not the keyword suggestion or a lookalike name
        self.assertEqual(refs["row"].clicked, 1)
        self.assertEqual(refs["keyword"].clicked, 0)
        self.assertEqual(refs["lookalike"].clicked, 0)
        self.assertEqual(refs["suggested"].clicked, 0)
        self.assertEqual(refs["button"].clicked, 1)
        self.assertEqual(refs["button"].text, "Mengikuti")
        self.assertEqual(driver.keycodes, [])  # Enter would open keywords

    def _instagram_account_sheet(self, accounts, active):
        """Profile page + account sheet as seen on a phone (y grows down)."""
        ig = "com.instagram.android:id/"

        class Box(FakeElement):
            def __init__(self, y, **kwargs):
                kwargs.setdefault("class_name", "android.view.ViewGroup")
                super().__init__(**kwargs)
                self.rect = {"x": 42, "y": y, "width": 996, "height": 160}

        tab = FakeElement(content_desc="Profil", resource_id=ig + "profile_tab")
        title = FakeElement(text=active, resource_id=ig + "action_bar_title")
        behind = Box(369, content_desc="0pengikut")  # profile page, not a row

        class Container(Box):  # sheet layout: no label, not clickable
            def get_attribute(self, name):
                return {"content-desc": "null", "clickable": "false"}.get(
                    name, super().get_attribute(name)
                )

        container = Container(1000, displayed=False)
        handle = Box(954, content_desc="Tutup", class_name="android.widget.Button",
                     displayed=False)
        rows = [Box(1038 + 170 * i, content_desc=name, displayed=False)
                for i, name in enumerate(accounts)]
        y = 1038 + 170 * len(accounts)
        add = Box(y, content_desc="Tambahkan Instagram",
                  class_name="android.widget.Button", displayed=False)
        facebook = Box(y + 300, content_desc=f"{active}, FACEBOOK akun, 26 notifikasi",
                       displayed=False)
        threads = Box(y + 480, content_desc=f"{active}, THREADS akun", displayed=False)
        sheet = [handle, container, *rows, add, facebook, threads]

        def open_sheet(e):
            for element in sheet:
                element.displayed = True

        def choose(row):
            def click(e):
                for element in sheet:
                    element.displayed = False
                title.text = row.content_desc
            return click

        title.on_click = open_sheet
        for row in rows:
            row.on_click = choose(row)
        elements = [tab, title, behind, *sheet]
        return elements, {"title": title, "rows": rows,
                          "others": [behind, container, facebook, threads, add]}

    def test_instagram_switch_to_next_account(self):
        elements, refs = self._instagram_account_sheet(
            ["marthaweldan", "second.acct"], active="marthaweldan"
        )
        result = InstagramPlatform().switch_account(
            FakeDriver(elements), "next", delay_range=(0, 0), timeout=0.1
        )
        self.assertEqual(result.status, "switched")
        self.assertEqual((result.from_account, result.to_account),
                         ("marthaweldan", "second.acct"))
        self.assertEqual(refs["rows"][1].clicked, 1)
        self.assertEqual(refs["rows"][0].clicked, 0)
        for element in refs["others"]:  # never Facebook/Threads/add account
            self.assertEqual(element.clicked, 0)

    def test_instagram_switch_by_name_and_already_active(self):
        elements, refs = self._instagram_account_sheet(
            ["marthaweldan", "second.acct", "third"], active="marthaweldan"
        )
        result = InstagramPlatform().switch_account(
            FakeDriver(elements), "@Third", delay_range=(0, 0), timeout=0.1
        )
        self.assertEqual(result.to_account, "third")
        self.assertEqual(refs["rows"][2].clicked, 1)

        elements, refs = self._instagram_account_sheet(
            ["marthaweldan", "second.acct"], active="marthaweldan"
        )
        result = InstagramPlatform().switch_account(
            FakeDriver(elements), "marthaweldan", delay_range=(0, 0), timeout=0.1
        )
        self.assertEqual(result.status, "already_active")
        self.assertEqual(refs["title"].clicked, 0)

    def test_instagram_switch_explains_a_single_account(self):
        elements, refs = self._instagram_account_sheet(
            ["marthaweldan"], active="marthaweldan"
        )
        driver = FakeDriver(elements)
        with self.assertRaisesRegex(Exception, "Only one Instagram account"):
            InstagramPlatform().switch_account(
                driver, "next", delay_range=(0, 0), timeout=0.1
            )
        for element in refs["others"] + refs["rows"]:
            self.assertEqual(element.clicked, 0)
        self.assertEqual(driver.keycodes, [4])  # sheet closed again

        elements, _ = self._instagram_account_sheet(
            ["marthaweldan", "b"], active="marthaweldan"
        )
        with self.assertRaisesRegex(Exception, "not signed in"):
            InstagramPlatform().switch_account(
                FakeDriver(elements), "nobody", delay_range=(0, 0), timeout=0.1
            )

    def test_instagram_follow_already_following(self):
        elements, refs = build_instagram_follow(button_label="Mengikuti")
        result = InstagramPlatform().follow_user(
            FakeDriver(elements), "target.account", delay_range=(0, 0), timeout=0.1
        )
        self.assertEqual(result.status, "already_following")
        self.assertEqual(refs["button"].clicked, 0)

    def test_instagram_follow_refuses_a_different_profile(self):
        elements, refs = build_instagram_follow(opened_title="someone.else")
        with self.assertRaisesRegex(Exception, "did not open the profile"):
            InstagramPlatform().follow_user(
                FakeDriver(elements), "target.account",
                delay_range=(0, 0), timeout=0.1,
            )
        self.assertEqual(refs["button"].clicked, 0)

    def test_instagram_follow_reports_a_tap_that_did_not_register(self):
        elements, refs = build_instagram_follow(after_follow=None)
        with self.assertRaisesRegex(Exception, "follow did not register"):
            InstagramPlatform().follow_user(
                FakeDriver(elements), "target.account",
                delay_range=(0, 0), timeout=0.1,
            )
        self.assertEqual(refs["button"].clicked, 1)

    def test_threads_post(self):
        elements, refs = build_post_elements(composer_text="Create")
        driver = FakeDriver(elements)

        result = ThreadsPlatform().create_post(
            driver, "Halo Threads", delay_range=(0, 0), timeout=0.1
        )

        self.assertEqual(result.status, STATUS_POSTED)
        self.assertTrue(result.posted)
        self.assertEqual(driver.activated, ["com.instagram.barcelona"])
        self.assertEqual(refs["composer"].clicked, 1)
        self.assertEqual(refs["editor"].text, "Halo Threads")
        self.assertEqual(refs["submit"].clicked, 1)

    def test_x_post_and_reply(self):
        elements, refs = build_post_elements(composer_text="Compose")
        driver = FakeDriver(elements)

        result = XPlatform().create_post(
            driver, "Halo X", delay_range=(0, 0), timeout=0.1
        )

        self.assertEqual(result.status, STATUS_POSTED)
        self.assertEqual(refs["editor"].text, "Halo X")

        elements, refs = build_comment_elements()
        driver = FakeDriver(elements)
        reply = XPlatform().comment_on_post(
            driver,
            "https://x.com/example/status/1",
            "Balasan",
            delay_range=(0, 0),
            timeout=0.1,
        )

        self.assertEqual(reply.status, STATUS_COMMENTED)
        self.assertEqual(driver.scripts[0][0], "mobile: deepLink")
        self.assertEqual(
            driver.scripts[0][1]["package"], "com.twitter.android"
        )
        self.assertEqual(refs["editor"].text, "Balasan")
        self.assertEqual(refs["send"].clicked, 1)

    def test_tiktok_already_following(self):
        elements, refs = build_follow_elements(following_text="Mengikuti")
        driver = FakeDriver(elements)

        result = TikTokPlatform().follow_user(
            driver, "target.account", delay_range=(0, 0), timeout=0.1
        )

        self.assertEqual(result.status, STATUS_ALREADY_FOLLOWING)
        self.assertFalse(result.followed)
        self.assertIsNone(refs["follow"])

    def test_facebook_like_on_reel_uses_the_icon_content_desc(self):
        """Reels render like as an icon: no text, only a long content-desc."""

        reel_like = FakeElement(
            content_desc="Tombol suka. Ketuk dua kali dan tahan untuk bereaksi.",
            class_name="android.widget.Button",
        )
        driver = FakeDriver([reel_like])

        result = facebook_adapter.FacebookPlatform().like_post(
            driver,
            "https://www.facebook.com/reel/1891373112222073",
            delay_range=(0, 0),
            timeout=0.1,
        )

        self.assertEqual(result.status, STATUS_LIKED)
        self.assertEqual(reel_like.clicked, 1)

    def test_facebook_like_on_a_reel_that_is_already_liked(self):
        pressed = FakeElement(
            content_desc=(
                "Tombol Suka, ditekan. Ketuk dua kali dan tahan untuk "
                "mengubah reaksi."
            ),
            class_name="android.widget.Button",
        )
        driver = FakeDriver([pressed])

        result = facebook_adapter.FacebookPlatform().like_post(
            driver,
            "https://www.facebook.com/reel/1891373112222073",
            delay_range=(0, 0),
            timeout=0.1,
        )

        self.assertEqual(result.status, "already_liked")
        self.assertEqual(pressed.clicked, 0)

    def test_facebook_like_checks_the_liked_state_before_clicking(self):
        """A pressed button also matches the like locator.

        ``descriptionContains`` ignores case on the device, so "Tombol Suka,
        ditekan…" matches the "Tombol suka" hint. The already-liked check has
        to run first or the flow would remove the like and report success.
        """

        pressed = FakeElement(
            content_desc="Tombol Suka, ditekan. Ketuk dua kali.",
            class_name="android.widget.Button",
        )
        feed = FakeElement(text="Suka", content_desc="Suka")
        driver = FakeDriver([pressed, feed])

        result = facebook_adapter.FacebookPlatform().like_post(
            driver,
            "https://www.facebook.com/reel/1891373112222073",
            delay_range=(0, 0),
            timeout=0.1,
        )

        self.assertEqual(result.status, "already_liked")
        self.assertEqual(pressed.clicked, 0)
        self.assertEqual(feed.clicked, 0)

    def test_facebook_like_on_a_feed_post_still_uses_the_text_label(self):
        feed_like = FakeElement(text="Suka", content_desc="Suka")
        driver = FakeDriver([feed_like])

        result = facebook_adapter.FacebookPlatform().like_post(
            driver,
            "https://www.facebook.com/example/posts/1",
            delay_range=(0, 0),
            timeout=0.1,
        )

        self.assertEqual(result.status, STATUS_LIKED)
        self.assertEqual(feed_like.clicked, 1)

    def test_description_all_locators_requires_every_fragment(self):
        locators = base.description_all_locators("ditekan", "suka")

        self.assertEqual(len(locators), 1)
        by, value = locators[0]
        self.assertEqual(by, base.BY_XPATH)
        self.assertIn(" and ", value)
        self.assertIn('"ditekan"', value)
        self.assertIn('"suka"', value)
        self.assertIn("translate(@content-desc", value)

    def test_instagram_like_and_save(self):
        like = FakeElement(
            text="Like", content_desc="Like",
            on_click=lambda e: setattr(e, "content_desc", "Disukai"),
        )
        driver = FakeDriver([like])
        result = InstagramPlatform().like_post(
            driver,
            "https://www.instagram.com/p/example/",
            delay_range=(0, 0),
            timeout=0.1,
        )
        self.assertEqual(result.status, STATUS_LIKED)
        self.assertEqual(like.clicked, 1)

        save = FakeElement(
            text="Save", content_desc="Save",
            on_click=lambda e: setattr(e, "content_desc", "Hapus dari Tersimpan"),
        )
        driver = FakeDriver([save])
        result = InstagramPlatform().save_post(
            driver,
            "https://www.instagram.com/p/example/",
            delay_range=(0, 0),
            timeout=0.1,
        )
        self.assertEqual(result.status, STATUS_SAVED)
        self.assertEqual(save.clicked, 1)

    def test_x_reply_to_post(self):
        elements, refs = build_comment_elements()
        driver = FakeDriver(elements)
        result = XPlatform().reply_to_post(
            driver,
            "https://x.com/example/status/1",
            "Balasan",
            delay_range=(0, 0),
            timeout=0.1,
        )
        self.assertEqual(result.status, STATUS_REPLIED)
        self.assertEqual(refs["editor"].text, "Balasan")
        self.assertEqual(refs["send"].clicked, 1)

    def test_comment_opens_the_comment_box_when_needed(self):
        elements, refs = build_comment_elements(comment_text="Komentari")
        refs["editor"].displayed = False

        class RevealDriver(FakeDriver):
            def find_elements(self, by, value):
                matches = super().find_elements(by, value)
                if refs["button"] in matches:
                    refs["editor"].displayed = True
                return matches

        driver = RevealDriver(elements)
        refs["send"].on_click = lambda e: _post_comment(driver, refs["editor"])
        result = InstagramPlatform().comment_on_post(
            driver,
            "https://www.instagram.com/p/abc123/",
            "Halo",
            delay_range=(0, 0),
            timeout=0.1,
        )

        self.assertTrue(result.commented)
        self.assertEqual(refs["button"].clicked, 1)
        self.assertEqual(refs["editor"].text, "")  # sent: box emptied
        self.assertEqual(driver.elements[-1].content_desc, "me mengatakan Halo")

    def test_instagram_comment_uses_the_real_composer(self):
        # Layout seen on a real phone: the composer is an AutoCompleteTextView
        # and the send control is an icon labelled "Posting".
        ig = "com.instagram.android:id/"
        button = FakeElement(
            content_desc="Komentar", resource_id=ig + "row_feed_button_comment"
        )
        editor = FakeElement(
            class_name="android.widget.AutoCompleteTextView",
            resource_id=ig + "layout_comment_thread_edittext_multiline",
            displayed=False,
        )
        send = FakeElement(
            content_desc="Posting",
            class_name="android.widget.ImageView",
            resource_id=ig + "layout_comment_thread_post_button_icon",
        )

        class SheetDriver(FakeDriver):
            def find_elements(self, by, value):
                if button.clicked:
                    editor.displayed = True
                return super().find_elements(by, value)

        driver = SheetDriver([button, editor, send])
        send.on_click = lambda e: _post_comment(driver, editor)
        result = InstagramPlatform().comment_on_post(
            driver,
            "https://www.instagram.com/share/ENqK4DUF2",
            "nice",
            delay_range=(0, 0),
            timeout=0.1,
        )

        self.assertTrue(result.commented)
        self.assertEqual(button.clicked, 1)
        self.assertEqual(editor.text, "")  # sent: box emptied
        self.assertEqual(driver.elements[-1].content_desc, "me mengatakan nice")
        self.assertEqual(send.clicked, 1)

    def test_instagram_save_uses_indonesian_labels(self):
        ig = "com.instagram.android:id/row_feed_button_save"
        button = FakeElement(
            content_desc="Tambahkan ke Tersimpan", resource_id=ig,
            on_click=lambda e: setattr(e, "content_desc", "Hapus dari Tersimpan"),
        )
        result = InstagramPlatform().save_post(
            FakeDriver([button]), "https://www.instagram.com/p/x/",
            delay_range=(0, 0), timeout=0.1,
        )
        self.assertEqual(result.status, STATUS_SAVED)
        self.assertEqual(button.clicked, 1)

        # Already saved: same id, other label -> must not be tapped (unsave)
        saved = FakeElement(content_desc="Hapus dari Tersimpan", resource_id=ig)
        result = InstagramPlatform().save_post(
            FakeDriver([saved]), "https://www.instagram.com/p/x/",
            delay_range=(0, 0), timeout=0.1,
        )
        self.assertEqual(result.status, "already_saved")
        self.assertEqual(saved.clicked, 0)

    def test_instagram_reports_actions_that_did_not_register(self):
        ig = "com.instagram.android:id/"
        url = "https://www.instagram.com/p/x/"
        fast = dict(delay_range=(0, 0), timeout=0.1)

        like = FakeElement(content_desc="Suka")  # tap ignored by the app
        with self.assertRaisesRegex(Exception, "like did not register"):
            InstagramPlatform().like_post(FakeDriver([like]), url, **fast)
        self.assertEqual(like.clicked, 1)

        save = FakeElement(content_desc="Tambahkan ke Tersimpan")
        with self.assertRaisesRegex(Exception, "save did not register"):
            InstagramPlatform().save_post(FakeDriver([save]), url, **fast)

        def composer():
            editor = FakeElement(
                class_name="android.widget.AutoCompleteTextView",
                resource_id=ig + "layout_comment_thread_edittext_multiline",
            )
            send = FakeElement(
                content_desc="Posting",
                resource_id=ig + "layout_comment_thread_post_button_icon",
            )
            return editor, send

        # Send tapped but the text stays in the box (e.g. blocked/offline)
        editor, send = composer()
        with self.assertRaisesRegex(Exception, "still in the comment box"):
            InstagramPlatform().comment_on_post(
                FakeDriver([editor, send]), url, "halo semua", **fast
            )

        # Box emptied but the comment never shows up in the list
        editor, send = composer()
        send.on_click = lambda e: setattr(editor, "text", "")
        with self.assertRaisesRegex(Exception, "does not appear"):
            InstagramPlatform().comment_on_post(
                FakeDriver([editor, send]), url, "halo semua", **fast
            )

    def test_instagram_reel_like_reads_the_heart_colour(self):
        # Reels keep the label "Suka" in both states; only the heart is red.
        import io
        from PIL import Image

        class Heart(FakeElement):
            rect = {"x": 10, "y": 10, "width": 20, "height": 20}

        class ScreenDriver(FakeDriver):
            def __init__(self, elements, red):
                super().__init__(elements)
                self.red = red

            def get_screenshot_as_png(self):
                image = Image.new("RGB", (40, 40), (0, 0, 0))
                if self.red:
                    image.paste((255, 48, 64), (12, 12, 28, 28))
                else:  # white outline of an unliked heart
                    image.paste((255, 255, 255), (12, 12, 28, 14))
                out = io.BytesIO()
                image.save(out, "PNG")
                return out.getvalue()

        url = "https://www.instagram.com/reels/x/"
        reel = "com.instagram.android:id/like_button"

        # Already liked: must not be tapped (a tap would unlike it)
        liked = Heart(content_desc="Suka", resource_id=reel)
        result = InstagramPlatform().like_post(
            ScreenDriver([liked], red=True), url, delay_range=(0, 0), timeout=0.1
        )
        self.assertEqual(result.status, "already_liked")
        self.assertEqual(liked.clicked, 0)

        # Not liked: tapped, then confirmed by the heart turning red
        button = Heart(content_desc="Suka", resource_id=reel)
        driver = ScreenDriver([button], red=False)
        button.on_click = lambda e: setattr(driver, "red", True)
        result = InstagramPlatform().like_post(
            driver, url, delay_range=(0, 0), timeout=0.1
        )
        self.assertEqual(result.status, STATUS_LIKED)
        self.assertEqual(button.clicked, 1)

        # Tap ignored: heart stays white -> reported as failed
        button = Heart(content_desc="Suka", resource_id=reel)
        with self.assertRaisesRegex(Exception, "like did not register"):
            InstagramPlatform().like_post(
                ScreenDriver([button], red=False), url,
                delay_range=(0, 0), timeout=0.1,
            )

    def test_verification_is_off_for_unchecked_platforms(self):
        like = FakeElement(content_desc="Like")  # label never changes
        result = TikTokPlatform().like_post(
            FakeDriver([like]), "https://www.tiktok.com/@a/video/1",
            delay_range=(0, 0), timeout=0.1,
        )
        self.assertEqual(result.status, STATUS_LIKED)

    def test_instagram_refuses_to_act_on_the_home_feed(self):
        # A link the app ignores leaves the feed open: the comment button
        # there belongs to some random post, so nothing may be tapped.
        logo = FakeElement(
            content_desc="Kabar Beranda Instagram",
            class_name="android.widget.ImageView",
            resource_id="com.instagram.android:id/title_logo",
        )
        feed_button = FakeElement(
            content_desc="Komentar",
            resource_id="com.instagram.android:id/row_feed_button_comment",
        )
        like = FakeElement(content_desc="Like")
        for action in ("comment", "like"):
            with self.subTest(action=action):
                driver = FakeDriver([logo, feed_button, like])
                with self.assertRaisesRegex(Exception, "home feed"):
                    if action == "comment":
                        InstagramPlatform().comment_on_post(
                            driver, "https://www.instagram.com/p/x/", "hai",
                            delay_range=(0, 0), timeout=0.1,
                        )
                    else:
                        InstagramPlatform().like_post(
                            driver, "https://www.instagram.com/p/x/",
                            delay_range=(0, 0), timeout=0.1,
                        )
                self.assertEqual(feed_button.clicked, 0)
                self.assertEqual(like.clicked, 0)

    def test_unsupported_media_posts_raise(self):
        driver = FakeDriver([])

        for adapter in (InstagramPlatform(), TikTokPlatform()):
            with self.subTest(platform=adapter.key):
                with self.assertRaises(PlatformActionNotSupported):
                    adapter.create_post(driver, "Halo")

    def test_argument_validation(self):
        driver = FakeDriver([])

        with self.assertRaises(ValueError):
            InstagramPlatform().follow_user(
                driver, "@", delay_range=(0, 0), timeout=0.1
            )
        with self.assertRaises(ValueError):
            ThreadsPlatform().create_post(
                driver, "x" * 501, delay_range=(0, 0), timeout=0.1
            )
        with self.assertRaises(ValueError):
            XPlatform().comment_on_post(
                driver, "ftp://x.com/status/1", "Halo", timeout=0.1
            )
        with self.assertRaises(ValueError):
            InstagramPlatform().follow_user(
                driver,
                "target",
                delay_range=(7, 3),
                timeout=0.1,
            )

    def test_default_random_delay_is_between_3_and_7_seconds(self):
        elements, _refs = build_instagram_follow()
        driver = FakeDriver(elements)

        with mock.patch.object(
            base.random, "uniform", return_value=5.0
        ) as uniform:
            result = InstagramPlatform().follow_user(
                driver, "target.account", timeout=0.1
            )

        self.assertTrue(result.followed)
        for call in uniform.call_args_list:
            self.assertEqual(call, mock.call(3.0, 7.0))
        self.assertGreaterEqual(
            self.sleep.call_args_list.count(mock.call(5.0)), 6
        )


if __name__ == "__main__":
    unittest.main()

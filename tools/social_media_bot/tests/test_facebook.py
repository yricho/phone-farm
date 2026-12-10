"""Unit tests for the Facebook follow flow.

The fake driver mimics the subset of the Appium/UiAutomator2 API used by
``facebook.follow_user`` so the flow can be verified without a real phone.
"""

import logging
import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import humanize  # noqa: E402

# Typing must be instant in tests: the delays are exercised separately. The
# profile is restored after this module so other test modules see the default.
_ORIGINAL_TYPING_PROFILE = humanize.PROFILE
_ORIGINAL_CHOOSER_WAIT = None
_ORIGINAL_VERIFY_WAIT = None
_ORIGINAL_SEND_SETTLE = None


def setUpModule():
    global _ORIGINAL_CHOOSER_WAIT, _ORIGINAL_VERIFY_WAIT, _ORIGINAL_SEND_SETTLE
    humanize.set_profile(humanize.TypingProfile((0.0, 0.0), (0.0, 0.0)))
    # Fake drivers never show the chooser; do not wait for it in every test.
    _ORIGINAL_CHOOSER_WAIT = facebook.CHOOSER_WAIT_SECONDS
    facebook.CHOOSER_WAIT_SECONDS = 0.0
    # Fake screens never show the sent text; do not wait for it either.
    _ORIGINAL_VERIFY_WAIT = facebook.VERIFY_WAIT_SECONDS
    facebook.VERIFY_WAIT_SECONDS = 0.0
    # Fake editors clear instantly; do not wait for a send to settle.
    _ORIGINAL_SEND_SETTLE = facebook.SEND_SETTLE_SECONDS
    facebook.SEND_SETTLE_SECONDS = 0.0


def tearDownModule():
    humanize.set_profile(_ORIGINAL_TYPING_PROFILE)
    facebook.CHOOSER_WAIT_SECONDS = _ORIGINAL_CHOOSER_WAIT
    facebook.VERIFY_WAIT_SECONDS = _ORIGINAL_VERIFY_WAIT
    facebook.SEND_SETTLE_SECONDS = _ORIGINAL_SEND_SETTLE

import facebook  # noqa: E402
from facebook import (  # noqa: E402
    FacebookAutomationError,
    comment_on_post,
    create_post,
    follow_user,
    reply_to_post,
    report_post,
)


class FakeElement:
    """Minimal UiAutomator2 element."""

    def __init__(
        self,
        text="",
        content_desc="",
        class_name="android.widget.TextView",
        resource_id="",
        displayed=True,
        bounds="",
        clickable=None,
        enabled=None,
        focusable=None,
        element_id=None,
    ):
        self.text = text
        self.content_desc = content_desc
        self.class_name = class_name
        self.resource_id = resource_id
        self.bounds = bounds
        self.displayed = displayed
        self.clickable = clickable
        self.enabled = enabled
        self.focusable = focusable
        #: Appium assigns an element id per node; two nodes can share
        #: resource-id/bounds, which is exactly the bug this drives.
        self.id = element_id
        self.location = {"x": 0, "y": 0}
        self.size = {"width": 0, "height": 0}
        self.clicked = 0

    def click(self):
        self.clicked += 1

    def clear(self):
        self.text = ""

    def send_keys(self, value):
        self.text += value

    def is_displayed(self):
        return self.displayed

    def is_enabled(self):
        return self.enabled is not False

    def get_attribute(self, name):
        return {
            "text": self.text,
            "content-desc": self.content_desc,
            "class": self.class_name,
            "resource-id": self.resource_id,
            "bounds": self.bounds,
            "clickable": self.clickable,
            "enabled": self.enabled,
            "focusable": self.focusable,
        }.get(name)


def _match_uiautomator(element, selector):
    for pattern in (
        "textContains",
        "descriptionContains",
        "textStartsWith",
        "descriptionStartsWith",
        "text",
    ):
        match = re.search(rf'{pattern}\("((?:[^"\\]|\\.)*)"\)', selector)
        if match is None:
            continue
        needle = match.group(1).replace('\\"', '"').replace("\\\\", "\\")
        if pattern == "text":
            return element.text == needle
        if pattern == "descriptionContains":
            return needle in element.content_desc
        if pattern == "textStartsWith":
            return element.text.startswith(needle)
        if pattern == "descriptionStartsWith":
            return element.content_desc.startswith(needle)
        return needle in element.text
    return False


class FakeSwitchTo:
    """Mimics ``driver.switch_to`` for the focused-element fallback."""

    def __init__(self):
        self.active_element = None


class FakeDriver:
    """Fake Appium driver resolving the locators used by ``follow_user``."""

    def __init__(self, elements, app_state=4):
        self.elements = list(elements)
        self.app_state = app_state
        self.activated = []
        self.keycodes = []
        self.keyboard_hidden = 0
        self.scripts = []
        self.script_error = None
        self.switch_to = FakeSwitchTo()
        self.page_source = ""
        self.swipes = []

    def get_window_size(self):
        return {"width": 1080, "height": 2400}

    def swipe(self, start_x, start_y, end_x, end_y, duration):
        self.swipes.append((start_x, start_y, end_x, end_y, duration))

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
        if self.script_error is not None:
            raise self.script_error
        return None

    def find_elements(self, by, value):
        return [element for element in self.elements if self._matches(element, by, value)]

    @classmethod
    def _matches(cls, element, by, value):
        if by == "accessibility id":
            return value in (element.content_desc, element.text)
        if by == "class name":
            return element.class_name == value
        if by == "id":
            return element.resource_id == value
        if by == "xpath":
            tokens = [
                first or second
                for first, second in re.findall(r'"([^"]*)"|\'([^\']*)\'', value)
            ]
            return any(
                token in (element.text, element.content_desc) for token in tokens
            )
        if by == "-android uiautomator":
            return _match_uiautomator(element, value)
        return False


def build_flow_elements(
    *,
    username="target.account",
    follow_text="Follow",
    following_text=None,
    with_people_tab=False,
):
    """Return (elements, refs) for one scripted Facebook flow."""
    search_entry = FakeElement(content_desc="Search")
    search_box = FakeElement(
        class_name="android.widget.EditText",
        resource_id="com.facebook.katana:id/search_edit_text",
    )
    profile = FakeElement(
        text=username,
        resource_id="com.facebook.katana:id/search_result_title",
    )

    elements = [search_entry, search_box, profile]
    refs = {
        "search_entry": search_entry,
        "search_box": search_box,
        "profile": profile,
        "people_tab": None,
        "follow": None,
        "following": None,
    }

    if with_people_tab:
        people_tab = FakeElement(text="People")
        elements.append(people_tab)
        refs["people_tab"] = people_tab

    if following_text is not None:
        following = FakeElement(text=following_text, content_desc=following_text)
        elements.append(following)
        refs["following"] = following
    else:
        follow = FakeElement(text=follow_text, content_desc=follow_text)
        elements.append(follow)
        refs["follow"] = follow

    return elements, refs


def build_composer_elements(
    *,
    prompt_text="What's on your mind, Tester?",
    button_text="Post",
    with_prompt=True,
    with_button=True,
):
    """Return (elements, refs) for one scripted post-composer flow."""
    prompt = FakeElement(text=prompt_text)
    editor = FakeElement(
        class_name="android.widget.EditText",
        resource_id="com.facebook.katana:id/composer_edit_text",
    )
    button = FakeElement(
        text=button_text,
        content_desc=button_text,
        class_name="android.widget.Button",
    )

    elements = [editor]
    if with_prompt:
        elements.insert(0, prompt)
    if with_button:
        elements.append(button)

    return elements, {"prompt": prompt, "editor": editor, "button": button}


class SubmitOnClickElement(FakeElement):
    """Send button that closes the composer when clicked."""

    def __init__(self, editor, **kwargs):
        super().__init__(**kwargs)
        self.editor = editor

    def click(self):
        super().click()
        self.editor.displayed = False


class RevealOnClickElement(FakeElement):
    """Element that makes another element visible when clicked."""

    def __init__(self, reveal_target, **kwargs):
        super().__init__(**kwargs)
        self.reveal_target = reveal_target

    def click(self):
        super().click()
        self.reveal_target.displayed = True


class CreateSheetButton(FakeElement):
    """Header "+" button that opens the create sheet (Postingan/Cerita/...)."""

    def __init__(self, items, **kwargs):
        super().__init__(**kwargs)
        self.items = list(items)

    def click(self):
        super().click()
        for item in self.items:
            item.displayed = True


class CreateSheetItem(FakeElement):
    """Item of the create sheet that opens a screen and closes the sheet."""

    def __init__(self, targets, **kwargs):
        super().__init__(**kwargs)
        self.targets = list(targets)
        self.sheet_items = []

    def click(self):
        super().click()
        for item in self.sheet_items:
            item.displayed = False
        for target in self.targets:
            target.displayed = True


def build_comment_elements(
    *,
    editor_visible=True,
    with_send_button=True,
    send_text="Send",
):
    """Return (elements, refs) for one scripted comment flow."""
    editor = FakeElement(
        class_name="android.widget.EditText",
        resource_id="com.facebook.katana:id/comment_edit_text",
        displayed=editor_visible,
    )
    comment_button = RevealOnClickElement(
        editor,
        text="Comment",
        content_desc="Comment",
        class_name="android.widget.Button",
    )
    send_button = SubmitOnClickElement(
        editor,
        text=send_text,
        content_desc=send_text,
        class_name="android.widget.Button",
    )

    elements = [comment_button, editor]
    if with_send_button:
        elements.append(send_button)

    return elements, {
        "comment_button": comment_button,
        "editor": editor,
        "send_button": send_button,
    }


def opened_urls(driver):
    """URLs the code opened, whatever the transport (deepLink or startActivity)."""

    urls = []
    for script, args in driver.scripts:
        args = args or {}
        if script == "mobile: deepLink":
            urls.append(args.get("url"))
        elif script == "mobile: startActivity" and "uri" in args:
            urls.append(args.get("uri"))
    return urls


def returned_to_feed(driver):
    """True when the code went back to the feed (launcher restart or fb://feed)."""

    for script, args in driver.scripts:
        args = args or {}
        if script == "mobile: startActivity" and str(args.get("component", "")).endswith(".LoginActivity"):
            return True
    return "fb://feed" in opened_urls(driver)


class FollowUserTests(unittest.TestCase):
    def setUp(self):
        sleep_patcher = mock.patch.object(facebook.time, "sleep")
        self.sleep = sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)

    def test_follow_opens_the_profile_url_when_search_has_no_matching_row(self):
        elements, refs = build_flow_elements()
        driver = FakeDriver([e for e in elements if e is not refs["profile"]])

        result = follow_user(driver, "target.account", timeout=0.2)

        self.assertEqual(result.status, facebook.STATUS_FOLLOWED)
        self.assertIn("https://www.facebook.com/target.account", opened_urls(driver))

    def test_follow_leaves_a_reel_player_even_though_it_has_a_search_button(self):
        elements, refs = build_flow_elements()
        driver = FakeDriver(elements)
        driver.current_activity = "com.facebook.katana.immersiveactivity.ImmersiveActivity"

        def to_feed(*_args, **_kwargs):
            driver.current_activity = "com.facebook.katana.activity.FbMainTabActivity"

        with mock.patch("facebook._return_to_feed", side_effect=to_feed) as back:
            result = follow_user(driver, "target.account", timeout=0.2)

        back.assert_called_once()
        self.assertEqual(result.status, facebook.STATUS_FOLLOWED)

    def test_follow_returns_to_the_feed_when_search_is_missing(self):
        elements, refs = build_flow_elements()
        search_entry = refs["search_entry"]
        driver = FakeDriver([e for e in elements if e is not search_entry])

        def reveal_feed(*_args, **_kwargs):
            driver.elements.append(search_entry)

        with mock.patch("facebook._return_to_feed", side_effect=reveal_feed) as back:
            result = follow_user(driver, "target.account", timeout=0.2)

        back.assert_called_once()
        self.assertEqual(search_entry.clicked, 1)
        self.assertEqual(result.status, facebook.STATUS_FOLLOWED)

    def test_follow_user_happy_path(self):
        elements, refs = build_flow_elements()
        driver = FakeDriver(elements)

        result = follow_user(driver, "target.account", timeout=0.2)

        self.assertEqual(result.status, facebook.STATUS_FOLLOWED)
        self.assertTrue(result.followed)
        self.assertEqual(result.button_text, "Follow")
        self.assertEqual(driver.activated, ["com.facebook.katana"])
        self.assertEqual(driver.keycodes, [66])
        self.assertEqual(refs["search_entry"].clicked, 1)
        self.assertEqual(refs["search_box"].text, "target.account")
        self.assertEqual(refs["profile"].clicked, 1)
        self.assertEqual(refs["follow"].clicked, 1)

    def test_follow_user_strips_leading_at(self):
        elements, refs = build_flow_elements()
        driver = FakeDriver(elements)

        result = follow_user(driver, "@target.account", timeout=0.2)

        self.assertEqual(result.username, "target.account")
        self.assertEqual(refs["search_box"].text, "target.account")

    def test_follow_user_taps_people_tab_when_present(self):
        elements, refs = build_flow_elements(with_people_tab=True)
        driver = FakeDriver(elements)

        follow_user(driver, "target.account", timeout=0.2)

        self.assertEqual(refs["people_tab"].clicked, 1)

    def test_follow_user_reports_already_following(self):
        elements, refs = build_flow_elements(following_text="Mengikuti")
        driver = FakeDriver(elements)

        result = follow_user(driver, "target.account", timeout=0.2)

        self.assertEqual(result.status, facebook.STATUS_ALREADY_FOLLOWING)
        self.assertFalse(result.followed)
        self.assertEqual(result.button_text, "Mengikuti")
        self.assertEqual(refs["profile"].clicked, 1)
        self.assertIsNone(refs["follow"])

    def test_follow_user_raises_when_follow_button_is_missing(self):
        search_entry = FakeElement(content_desc="Search")
        search_box = FakeElement(
            class_name="android.widget.EditText",
            resource_id="com.facebook.katana:id/search_edit_text",
        )
        profile = FakeElement(text="target.account")
        driver = FakeDriver([search_entry, search_box, profile])

        with self.assertRaises(FacebookAutomationError) as ctx:
            follow_user(driver, "target.account", timeout=0.05)

        self.assertIn("Follow button", str(ctx.exception))

    def test_follow_user_wraps_driver_errors(self):
        class BrokenActivateDriver(FakeDriver):
            def activate_app(self, package):
                raise RuntimeError("app not installed")

        with self.assertRaises(FacebookAutomationError) as ctx:
            follow_user(BrokenActivateDriver([]), "target.account", timeout=0.1)

        self.assertIn("app not installed", str(ctx.exception))
        self.assertIsInstance(ctx.exception.__cause__, RuntimeError)

    def test_follow_user_validates_arguments(self):
        driver = FakeDriver([])
        for username in ["", "   ", "@", "bad\nname", "\t", None, 123]:
            with self.subTest(username=username):
                with self.assertRaises(ValueError):
                    follow_user(driver, username, timeout=0.1)

        for delay_range in [(7, 3), (-1, 5), (3,), "ab"]:
            with self.subTest(delay_range=delay_range):
                with self.assertRaises(ValueError):
                    follow_user(
                        driver,
                        "target.account",
                        delay_range=delay_range,
                        timeout=0.1,
                    )

        for timeout in (0, -1):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    follow_user(driver, "target.account", timeout=timeout)

    def test_default_random_delay_is_between_3_and_7_seconds(self):
        elements, _refs = build_flow_elements()
        driver = FakeDriver(elements)

        with mock.patch.object(facebook.random, "uniform", return_value=5.0) as uniform:
            result = follow_user(driver, "target.account", timeout=0.2)

        self.assertTrue(result.followed)
        for call in uniform.call_args_list:
            self.assertEqual(call, mock.call(3.0, 7.0))
        self.assertGreaterEqual(self.sleep.call_args_list.count(mock.call(5.0)), 6)

    def test_escape_helpers(self):
        self.assertEqual(
            facebook._escape_uiautomator('a"b\\c'),
            'a\\"b\\\\c',
        )
        self.assertEqual(facebook._xpath_literal("target"), '"target"')
        literal = facebook._xpath_literal("a\"b'c")
        self.assertTrue(literal.startswith("concat("))
        self.assertIn('"', literal)
        self.assertIn("'", literal)


class ButtonPrecheckTests(unittest.TestCase):
    def test_absent_button_needs_no_element_queries(self):
        driver = FakeDriver([])
        driver.page_source = '<hierarchy><node text="Postingan baru" content-desc="Postingan baru" /></hierarchy>'

        matching = facebook._locally_matching_locators(driver, facebook._post_button_locators())

        # Only the "starts with Posting" rules can match the screen title, as on
        # the phone; the exact "Post" button rule must not.
        self.assertEqual(len(matching), 2)
        self.assertTrue(all("StartsWith(\"Posting\")" in value for _by, value in matching))

    def test_screen_without_any_label_needs_no_queries(self):
        driver = FakeDriver([])
        driver.page_source = '<hierarchy><node text="Kabar" content-desc="" /></hierarchy>'

        self.assertEqual(facebook._locally_matching_locators(driver, facebook._post_button_locators()), [])

    def test_present_button_keeps_only_matching_locators(self):
        driver = FakeDriver([])
        driver.page_source = '<hierarchy><node text="Berikutnya" content-desc="" /></hierarchy>'

        matching = facebook._locally_matching_locators(driver, facebook._next_button_locators())

        self.assertTrue(matching)
        self.assertTrue(all("Berikutnya" in value for _by, value in matching))

    def test_unknown_locator_shapes_fall_back_to_the_phone(self):
        driver = FakeDriver([])
        driver.page_source = "<hierarchy />"
        locators = [(facebook.BY_ANDROID_UIAUTOMATOR, 'new UiSelector().resourceIdMatches(".*send.*")')]

        self.assertIsNone(facebook._locally_matching_locators(driver, locators))

    def test_missing_page_source_falls_back_to_the_phone(self):
        driver = FakeDriver([])
        driver.page_source = ""

        self.assertIsNone(facebook._locally_matching_locators(driver, facebook._post_button_locators()))


class PostVerificationTests(unittest.TestCase):
    def setUp(self):
        sleep_patcher = mock.patch.object(facebook.time, "sleep")
        sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)

    def test_post_not_on_screen_is_unconfirmed_and_not_retried(self):
        import errors

        elements, refs = build_composer_elements()
        driver = FakeDriver(elements)
        # The Post button is on screen, but the published text never shows up.
        driver.page_source = '<hierarchy><node text="Post" /></hierarchy>'

        with self.assertRaises(errors.UnconfirmedActionError):
            create_post(driver, "Halo dari phone farm!")

        self.assertEqual(refs["button"].clicked, 1)
        self.assertEqual(refs["prompt"].clicked, 1)  # one attempt only

    def test_truncated_long_post_still_counts_as_visible(self):
        long_text = "Halo " * 40
        shown = long_text[:70] + " … Lihat selengkapnya"
        driver = FakeDriver([])
        driver.page_source = f'<hierarchy><android.widget.TextView text="{shown}" /></hierarchy>'

        facebook._verify_text_visible(
            driver, long_text, logging.getLogger("t"), what="post",
            prefix_chars=facebook.POST_MATCH_PREFIX, timeout=0,
        )


class CreatePostTests(unittest.TestCase):
    def setUp(self):
        sleep_patcher = mock.patch.object(facebook.time, "sleep")
        self.sleep = sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)

    def test_create_post_happy_path(self):
        elements, refs = build_composer_elements()
        driver = FakeDriver(elements)

        result = create_post(driver, "Halo dari phone farm!")

        self.assertEqual(result.status, facebook.STATUS_POSTED)
        self.assertTrue(result.posted)
        self.assertEqual(result.button_text, "Post")
        self.assertEqual(result.post_text, "Halo dari phone farm!")
        self.assertEqual(driver.activated, ["com.facebook.katana"])
        self.assertEqual(refs["prompt"].clicked, 1)
        self.assertEqual(refs["editor"].text, "Halo dari phone farm!")
        self.assertEqual(refs["button"].clicked, 1)
        self.assertEqual(driver.keyboard_hidden, 1)

    def test_create_post_dry_run_never_taps_post(self):
        elements, refs = build_composer_elements()
        driver = FakeDriver(elements)

        result = create_post(driver, "Halo uji", dry_run=True)

        self.assertEqual(result.status, facebook.STATUS_DRY_RUN)
        self.assertFalse(result.posted)
        self.assertEqual(refs["button"].clicked, 0)
        self.assertEqual(refs["editor"].text, "")
        self.assertIn(facebook.KEYCODE_BACK, driver.keycodes)

    def test_create_post_supports_indonesian_labels(self):
        elements, refs = build_composer_elements(
            prompt_text="Apa yang Anda pikirkan, Tester?",
            button_text="Posting",
        )
        driver = FakeDriver(elements)

        result = create_post(driver, "Halo dunia")

        self.assertTrue(result.posted)
        self.assertEqual(result.button_text, "Posting")
        self.assertEqual(refs["button"].clicked, 1)

    def test_create_post_taps_the_editor_before_typing(self):
        elements, refs = build_composer_elements()
        driver = FakeDriver(elements)

        create_post(driver, "Halo")

        self.assertEqual(refs["editor"].clicked, 1)

    def _build_create_sheet(
        self,
        *,
        header_label="Buat postingan",
        post_item="Postingan",
        markers=("Cerita", "Reel", "Siaran langsung"),
        button_text="Posting",
    ):
        """Return (driver, refs) for a build whose composer is a create sheet."""
        editor = FakeElement(
            class_name="android.widget.EditText",
            resource_id="com.facebook.katana:id/composer_edit_text",
            displayed=False,
            element_id="editor-node",
        )
        button = FakeElement(
            text=button_text,
            content_desc=button_text,
            class_name="android.widget.Button",
            displayed=False,
            element_id="post-button",
        )
        metadata = [
            FakeElement(text=label, displayed=False, element_id=f"sheet-{index}")
            for index, label in enumerate(markers)
        ]
        postingan = CreateSheetItem(
            [editor, button], text=post_item, displayed=False, element_id="sheet-post"
        )
        sheet_items = [postingan, *metadata]
        postingan.sheet_items = sheet_items
        header = CreateSheetButton(
            sheet_items,
            content_desc=header_label,
            class_name="android.widget.ImageView",
            element_id="header-create",
        )
        driver = FakeDriver([header, *sheet_items, editor, button])
        refs = {
            "header": header,
            "postingan": postingan,
            "markers": metadata,
            "editor": editor,
            "button": button,
        }
        return driver, refs

    def test_create_post_taps_postingan_in_the_create_sheet(self):
        driver, refs = self._build_create_sheet()

        result = create_post(driver, "Halo dari sheet")

        self.assertTrue(result.posted)
        self.assertEqual(result.button_text, "Posting")
        self.assertEqual(refs["header"].clicked, 1)
        self.assertEqual(refs["postingan"].clicked, 1)
        for marker in refs["markers"]:
            self.assertEqual(marker.clicked, 0)
        self.assertEqual(refs["editor"].text, "Halo dari sheet")
        self.assertEqual(refs["button"].clicked, 1)

    def test_create_post_opens_the_create_sheet_from_the_header_button(self):
        # Some builds expose the header "+" only as "Buat", not as the longer
        # composer prompt, so the composer probe finds nothing at first.
        driver, refs = self._build_create_sheet(header_label="Buat")

        with mock.patch.object(facebook, "COMPOSER_FIRST_WAIT", 0.02):
            result = create_post(driver, "Halo menu", timeout=0.5)

        self.assertTrue(result.posted)
        self.assertEqual(refs["header"].clicked, 1)
        self.assertEqual(refs["postingan"].clicked, 1)
        self.assertEqual(refs["editor"].text, "Halo menu")

    def test_create_post_handles_the_create_sheet_in_english(self):
        driver, refs = self._build_create_sheet(
            header_label="Create post",
            post_item="Post",
            markers=("Story", "Reel", "Live"),
            button_text="Post",
        )

        result = create_post(driver, "Hello sheet")

        self.assertTrue(result.posted)
        self.assertEqual(result.button_text, "Post")
        self.assertEqual(refs["postingan"].clicked, 1)
        self.assertEqual(refs["editor"].text, "Hello sheet")

    def test_create_post_reuses_a_create_sheet_left_open(self):
        driver, refs = self._build_create_sheet()
        refs["header"].displayed = False
        for item in [refs["postingan"], *refs["markers"]]:
            item.displayed = True

        with mock.patch.object(facebook, "COMPOSER_FIRST_WAIT", 0.02):
            result = create_post(driver, "Halo sisa sheet", timeout=0.5)

        self.assertTrue(result.posted)
        self.assertEqual(refs["header"].clicked, 0)
        self.assertEqual(refs["postingan"].clicked, 1)
        self.assertEqual(refs["editor"].text, "Halo sisa sheet")

    def test_postingan_label_without_the_create_sheet_is_not_tapped(self):
        # A feed card may contain "Postingan"; without the other sheet tiles it
        # must not be mistaken for the create-sheet item.
        label = FakeElement(text="Postingan", element_id="feed-postingan")
        driver = FakeDriver([label])

        with mock.patch.object(facebook, "COMPOSER_FIRST_WAIT", 0.02):
            with self.assertRaises(FacebookAutomationError) as ctx:
                create_post(driver, "Halo", timeout=0.05)

        self.assertIn("post composer", str(ctx.exception))
        self.assertEqual(label.clicked, 0)

    def test_feed_card_mentioning_buat_is_not_tapped_as_the_create_button(self):
        card = FakeElement(text="Buat", element_id="feed-create")
        card.location = {"x": 0, "y": 200}
        card.size = {"width": 1080, "height": 600}
        driver = FakeDriver([card])

        with mock.patch.object(facebook, "COMPOSER_FIRST_WAIT", 0.02):
            with self.assertRaises(FacebookAutomationError):
                create_post(driver, "Halo", timeout=0.05)

        self.assertEqual(card.clicked, 0)

    def test_create_post_handles_separate_composer_page(self):
        class RevealPage(FakeElement):
            def __init__(self, targets, **kwargs):
                super().__init__(**kwargs)
                self.targets = targets

            def click(self):
                super().click()
                for target in self.targets:
                    target.displayed = True

        editor = FakeElement(class_name="android.widget.EditText", displayed=False)
        button = FakeElement(
            text="Bagikan",
            content_desc="Bagikan",
            class_name="android.widget.Button",
            displayed=False,
        )
        composer = RevealPage([editor, button], text="Apa yang Anda pikirkan?")
        driver = FakeDriver([composer, editor, button])

        result = create_post(driver, "Halo halaman baru")

        self.assertTrue(result.posted)
        self.assertEqual(result.button_text, "Bagikan")
        self.assertEqual(editor.text, "Halo halaman baru")
        self.assertEqual(button.clicked, 1)

    def test_create_post_ignores_disabled_post_button(self):
        class Disabled(FakeElement):
            def get_attribute(self, name):
                if name == "clickable":
                    return "false"
                return super().get_attribute(name)

        prompt = FakeElement(text="What's on your mind, Tester?")
        editor = FakeElement(class_name="android.widget.EditText")
        disabled = Disabled(
            text="Post", content_desc="Post", class_name="android.widget.Button"
        )
        enabled = FakeElement(
            text="Bagikan", content_desc="Bagikan", class_name="android.widget.Button"
        )
        driver = FakeDriver([prompt, editor, disabled, enabled])

        result = create_post(driver, "Halo")

        self.assertEqual(result.button_text, "Bagikan")
        self.assertEqual(disabled.clicked, 0)
        self.assertEqual(enabled.clicked, 1)

    def test_create_post_skips_feed_composer_edittext(self):
        # The feed pill "Apa yang Anda pikirkan?" is an EditText on many builds;
        # it must never receive the post text.
        feed_pill = FakeElement(
            text="Apa yang Anda pikirkan?",
            class_name="android.widget.EditText",
            resource_id="com.facebook.katana:id/feed_composer",
        )
        editor = FakeElement(
            class_name="android.widget.EditText",
            resource_id="com.facebook.katana:id/composer_edit_text",
        )
        button = FakeElement(
            text="Posting",
            content_desc="Posting",
            class_name="android.widget.Button",
        )
        driver = FakeDriver([feed_pill, editor, button])

        result = create_post(driver, "Halo halaman baru")

        self.assertTrue(result.posted)
        self.assertEqual(feed_pill.text, "Apa yang Anda pikirkan?")
        self.assertEqual(editor.text, "Halo halaman baru")
        self.assertEqual(editor.clicked, 1)

    def test_create_post_handles_two_step_composer(self):
        class RevealOnClick(FakeElement):
            def __init__(self, targets, **kwargs):
                super().__init__(**kwargs)
                self.targets = targets

            def click(self):
                super().click()
                for target in self.targets:
                    target.displayed = True

        editor = FakeElement(class_name="android.widget.EditText")
        final_button = FakeElement(
            text="Posting",
            content_desc="Posting",
            class_name="android.widget.Button",
            displayed=False,
        )
        next_button = RevealOnClick(
            [final_button],
            text="Berikutnya",
            content_desc="Berikutnya",
            class_name="android.widget.Button",
        )
        feed_prompt = FakeElement(text="Apa yang Anda pikirkan?")
        driver = FakeDriver([feed_prompt, editor, next_button, final_button])

        result = create_post(driver, "Halo dua langkah")

        self.assertTrue(result.posted)
        self.assertEqual(result.button_text, "Posting")
        self.assertEqual(next_button.clicked, 1)
        self.assertEqual(final_button.clicked, 1)
        self.assertEqual(editor.text, "Halo dua langkah")

    def test_create_post_taps_done_on_a_dedicated_text_screen(self):
        class RevealOnClick(FakeElement):
            def __init__(self, targets, **kwargs):
                super().__init__(**kwargs)
                self.targets = targets

            def click(self):
                super().click()
                for target in self.targets:
                    target.displayed = True

        editor = FakeElement(class_name="android.widget.EditText")
        final_button = FakeElement(
            text="Posting",
            content_desc="Posting",
            class_name="android.widget.Button",
            displayed=False,
        )
        next_button = RevealOnClick(
            [final_button],
            text="Berikutnya",
            content_desc="Berikutnya",
            class_name="android.widget.Button",
        )
        next_button.displayed = False
        done_button = RevealOnClick(
            [next_button],
            text="Selesai",
            content_desc="Selesai",
            class_name="android.widget.Button",
        )
        feed_prompt = FakeElement(text="Apa yang Anda pikirkan?")
        driver = FakeDriver(
            [feed_prompt, editor, done_button, next_button, final_button]
        )

        result = create_post(driver, "Halo selesai")

        self.assertTrue(result.posted)
        self.assertEqual(result.button_text, "Posting")
        self.assertEqual(done_button.clicked, 1)
        self.assertEqual(next_button.clicked, 1)
        self.assertEqual(final_button.clicked, 1)
        self.assertEqual(editor.text, "Halo selesai")
        # The Done tap commits the text; the keyboard is never dismissed with
        # Back first, which could close the text screen and lose the input.
        self.assertEqual(driver.keyboard_hidden, 0)

    def test_create_post_preserves_multiline_text(self):
        elements, refs = build_composer_elements()
        driver = FakeDriver(elements)
        text = "Baris 1\nBaris 2\n#farm"

        create_post(driver, text)

        self.assertEqual(refs["editor"].text, text)

    def test_create_post_does_not_click_editor_typed_as_post(self):
        elements, refs = build_composer_elements(button_text="Post")
        driver = FakeDriver(elements)

        result = create_post(driver, "Post")

        self.assertTrue(result.posted)
        self.assertEqual(refs["editor"].text, "Post")
        self.assertEqual(refs["button"].clicked, 1)
        # The editor is tapped once to focus it; it must never be the element
        # that submits the post (the Button is).
        self.assertEqual(refs["editor"].clicked, 1)
        self.assertEqual(result.button_text, "Post")

    def test_create_post_ignores_identical_bounds_between_pill_and_editor(self):
        # UiAutomator2 can report the same resource-id/bounds for two different
        # nodes: the feed pill and the editor of the screen it opens. They must
        # be told apart by element id, otherwise the editor is excluded and the
        # flow times out waiting for it.
        same_bounds = "[0,200][1080,320]"
        pill = FakeElement(
            text="Apa yang Anda pikirkan?",
            class_name="android.widget.EditText",
            bounds=same_bounds,
            element_id="pill-node",
        )
        editor = FakeElement(
            class_name="android.widget.EditText",
            bounds=same_bounds,
            element_id="editor-node",
        )
        button = FakeElement(
            text="Posting",
            content_desc="Posting",
            class_name="android.widget.Button",
            element_id="post-button",
        )
        driver = FakeDriver([pill, editor, button])

        result = create_post(driver, "Halo node baru")

        self.assertTrue(result.posted)
        self.assertEqual(editor.text, "Halo node baru")
        self.assertEqual(pill.text, "Apa yang Anda pikirkan?")
        self.assertEqual(button.clicked, 1)

    def test_create_post_recovers_when_composer_screen_is_already_open(self):
        # A previous failed run can leave Facebook on "Postingan baru"; the
        # element found as the composer is then the editor itself.
        editor = FakeElement(
            text="Apa yang Anda pikirkan?",
            class_name="android.widget.EditText",
            resource_id="com.facebook.katana:id/composer_edit_text",
            element_id="editor-node",
        )
        button = FakeElement(
            text="Posting",
            content_desc="Posting",
            class_name="android.widget.Button",
            element_id="post-button",
        )
        driver = FakeDriver([editor, button])
        driver.switch_to.active_element = editor

        result = create_post(driver, "Halo lanjutan", timeout=0.1)

        self.assertTrue(result.posted)
        self.assertEqual(editor.text, "Halo lanjutan")
        self.assertEqual(button.clicked, 1)

    def test_create_post_taps_the_composer_again_when_nothing_opens(self):
        editor = FakeElement(
            class_name="android.widget.EditText",
            displayed=False,
            element_id="editor-node",
        )
        button = FakeElement(
            text="Bagikan",
            content_desc="Bagikan",
            class_name="android.widget.Button",
            displayed=False,
            element_id="post-button",
        )

        class RevealOnSecondTap(FakeElement):
            def __init__(self, targets, **kwargs):
                super().__init__(**kwargs)
                self.targets = targets

            def click(self):
                super().click()
                if self.clicked >= 2:
                    for target in self.targets:
                        target.displayed = True

        composer = RevealOnSecondTap(
            [editor, button],
            text="What's on your mind, Tester?",
            element_id="composer-node",
        )
        driver = FakeDriver([composer, editor, button])

        result = create_post(driver, "Halo ulang", timeout=0.1)

        self.assertTrue(result.posted)
        self.assertEqual(composer.clicked, 2)
        self.assertEqual(editor.text, "Halo ulang")

    def test_create_post_accepts_wrapped_post_label_and_taps_by_coordinate(self):
        class Stubborn(FakeElement):
            def click(self):
                super().click()
                raise RuntimeError("element is not clickable")

        prompt = FakeElement(text="Apa yang Anda pikirkan?", element_id="prompt-node")
        editor = FakeElement(
            class_name="android.widget.EditText", element_id="editor-node"
        )
        wrapped = Stubborn(
            text="Posting sekarang",
            content_desc="Posting sekarang",
            class_name="android.widget.TextView",
            clickable="false",
            element_id="wrapped-button",
        )
        wrapped.location = {"x": 900, "y": 180}
        wrapped.size = {"width": 120, "height": 80}
        driver = FakeDriver([prompt, editor, wrapped])

        result = create_post(driver, "Halo label", timeout=0.1)

        self.assertTrue(result.posted)
        self.assertEqual(wrapped.clicked, 1)
        self.assertIn(
            ("mobile: clickGesture", {"x": 960, "y": 220}), driver.scripts
        )

    def test_create_post_finds_a_view_based_editor_placeholder(self):
        prompt = FakeElement(text="Apa yang Anda pikirkan?", element_id="prompt-node")
        editor = FakeElement(
            text="Tulis sesuatu...",
            class_name="android.view.View",
            clickable="true",
            element_id="view-editor",
        )
        button = FakeElement(
            text="Posting",
            content_desc="Posting",
            class_name="android.widget.Button",
            element_id="post-button",
        )
        driver = FakeDriver([prompt, editor, button])

        result = create_post(driver, "Halo view")

        self.assertTrue(result.posted)
        self.assertIn("Halo view", editor.text)

    def test_feed_prompt_button_is_replaced_by_the_real_text_field(self):
        prompt = FakeElement(text="Apa yang Anda pikirkan?", class_name="android.widget.Button")
        field = FakeElement(class_name="android.widget.EditText")
        driver = FakeDriver([field])

        found = facebook._live_post_editor(driver, prompt, 0.1, logging.getLogger("t"))

        self.assertIs(found, field)

    def test_post_typing_continues_when_the_placeholder_handle_goes_stale(self):
        # On the phone the editor handle is found through the placeholder text;
        # once the first word replaces the placeholder, that handle is stale.
        class StaleElementReferenceException(Exception):
            pass

        field = FakeElement(class_name="android.widget.EditText")

        class PlaceholderHandle(FakeElement):
            def send_keys(self, value):
                if field.text:
                    raise StaleElementReferenceException("placeholder is gone")
                field.text = value

        handle = PlaceholderHandle(class_name="android.widget.EditText")
        feed_pill = FakeElement(
            text="Apa yang Anda pikirkan?", class_name="android.widget.EditText"
        )
        driver = FakeDriver([feed_pill, field])

        with mock.patch.object(humanize, "PROFILE", humanize.TypingProfile()), \
                mock.patch("humanize.time.sleep"), \
                mock.patch.object(facebook, "_clear", side_effect=lambda el, log: setattr(el, "text", "") if el is field else None):
            rebound = None
            try:
                humanize.human_type(handle, "hello semuanya, selamat sore")
            except StaleElementReferenceException as exc:
                self.assertTrue(facebook._is_stale_element(exc))
                rebound = facebook._rebind_typed_field(driver, "hello semuanya, selamat sore")

        self.assertIs(rebound, field)
        self.assertEqual(feed_pill.text, "Apa yang Anda pikirkan?")

    def test_stale_post_field_is_retried_once_before_submitting(self):
        class StaleElementReferenceException(Exception):
            pass

        calls = []

        def flaky(driver, text, package, timeout, low, high, log, state):
            calls.append(1)
            if len(calls) == 1:
                raise StaleElementReferenceException("stale")
            return facebook.PostResult(text, facebook.STATUS_POSTED, "Posting")

        with mock.patch("facebook._publish_post", side_effect=flaky):
            result = create_post(FakeDriver([]), "Halo", delay_range=(0, 0))

        self.assertTrue(result.posted)
        self.assertEqual(len(calls), 2)

    def test_stale_after_submit_is_not_retried(self):
        class StaleElementReferenceException(Exception):
            pass

        calls = []

        def submitted_then_stale(driver, text, package, timeout, low, high, log, state):
            calls.append(1)
            state["submitted"] = True
            raise StaleElementReferenceException("stale after Post")

        with mock.patch("facebook._publish_post", side_effect=submitted_then_stale):
            with self.assertRaises(FacebookAutomationError):
                create_post(FakeDriver([]), "Halo", delay_range=(0, 0))

        self.assertEqual(len(calls), 1)

    def test_open_composer_with_text_in_an_autocomplete_field_is_reused(self):
        # The 2026 composer field is an AutoCompleteTextView; with a draft in it
        # there is no placeholder, so only the class can identify it.
        title = FakeElement(text="Postingan baru", content_desc="Postingan baru")
        field = FakeElement(
            text="teks lama", class_name="android.widget.AutoCompleteTextView"
        )
        driver = FakeDriver([title, field])

        editor = facebook._reuse_open_composer(driver, 0.1, logging.getLogger("t"))

        self.assertIs(editor, field)

    def test_post_preview_left_open_is_backed_out_of(self):
        driver = FakeDriver([])
        driver.current_activity = "com.facebook.composer.preview.activity.ComposerPreviewActivity"

        self.assertTrue(facebook._leave_composer_preview(driver, logging.getLogger("t")))
        self.assertEqual(driver.keycodes, [facebook.KEYCODE_BACK])

    def test_feed_is_not_touched_by_the_preview_check(self):
        driver = FakeDriver([])
        driver.current_activity = "com.facebook.katana.LoginActivity"

        self.assertFalse(facebook._leave_composer_preview(driver, logging.getLogger("t")))
        self.assertEqual(driver.keycodes, [])

    def test_create_post_saves_ui_dump_when_it_fails(self):
        driver = FakeDriver([])
        driver.page_source = "<hierarchy rotation='0' />"
        driver.get_screenshot_as_png = lambda: b"\x89PNG-fake"

        with tempfile.TemporaryDirectory() as directory:
            with mock.patch.dict(
                os.environ, {"GADS_UI_DUMP_DIR": directory}, clear=False
            ):
                with self.assertRaises(FacebookAutomationError) as ctx:
                    create_post(driver, "Halo", timeout=0.05)

            self.assertIn("post composer", str(ctx.exception))
            self.assertIn("UI dump:", str(ctx.exception))
            saved = os.listdir(directory)

        self.assertTrue(any(name.endswith(".xml") for name in saved))
        self.assertTrue(any(name.endswith(".png") for name in saved))

    def test_create_post_survives_a_broken_page_source(self):
        class BrokenSource(FakeDriver):
            @property
            def page_source(self):
                raise RuntimeError("session is gone")

            @page_source.setter
            def page_source(self, value):
                pass

        driver = BrokenSource([])

        with self.assertRaises(FacebookAutomationError) as ctx:
            create_post(driver, "Halo", timeout=0.05)

        self.assertIn("post composer", str(ctx.exception))

    def test_create_post_reuses_a_composer_screen_left_open(self):
        title = FakeElement(text="Postingan baru", element_id="title-node")
        editor = FakeElement(
            text="Apa yang Anda pikirkan?",
            class_name="android.widget.EditText",
            resource_id="com.facebook.katana:id/composer_edit_text",
            element_id="editor-node",
        )
        button = FakeElement(
            text="Posting",
            content_desc="Posting",
            class_name="android.widget.Button",
            element_id="post-button",
        )
        driver = FakeDriver([title, editor, button])

        result = create_post(driver, "Halo dari draf")

        self.assertTrue(result.posted)
        self.assertEqual(editor.text, "Halo dari draf")
        self.assertEqual(button.clicked, 1)
        # The composer was already open, so there was no need to reset the feed.
        self.assertEqual(opened_urls(driver), [])

    def test_create_post_returns_to_the_feed_when_the_composer_is_missing(self):
        prompt = FakeElement(
            text="Apa yang Anda pikirkan?",
            displayed=False,
            element_id="prompt-node",
        )
        editor = FakeElement(
            class_name="android.widget.EditText", element_id="editor-node"
        )
        button = FakeElement(
            text="Posting",
            content_desc="Posting",
            class_name="android.widget.Button",
            element_id="post-button",
        )

        class FeedAfterDeepLink(FakeDriver):
            def execute_script(self, script, args=None):
                super().execute_script(script, args)
                args = args or {}
                if (
                    args.get("url", args.get("uri")) == "fb://feed"
                    or str(args.get("component", "")).endswith(".LoginActivity")
                ):
                    prompt.displayed = True

        driver = FeedAfterDeepLink([prompt, editor, button])

        with mock.patch.object(facebook, "COMPOSER_FIRST_WAIT", 0.02):
            result = create_post(driver, "Halo feed", timeout=0.5)

        self.assertTrue(result.posted)
        self.assertTrue(returned_to_feed(driver))
        self.assertEqual(editor.text, "Halo feed")

    def test_create_post_taps_the_home_tab_to_reach_the_composer(self):
        prompt = FakeElement(
            text="Apa yang Anda pikirkan?",
            displayed=False,
            element_id="prompt-node",
        )
        editor = FakeElement(
            class_name="android.widget.EditText", element_id="editor-node"
        )
        button = FakeElement(
            text="Posting",
            content_desc="Posting",
            class_name="android.widget.Button",
            element_id="post-button",
        )

        class HomeTab(FakeElement):
            def click(self):
                super().click()
                prompt.displayed = True

        home = HomeTab(
            content_desc="Home, tab, 1 of 5",
            class_name="android.view.ViewGroup",
            element_id="home-tab",
        )
        home.location = {"x": 90, "y": 2200}
        home.size = {"width": 140, "height": 140}
        driver = FakeDriver([home, prompt, editor, button])

        with mock.patch.object(facebook, "COMPOSER_FIRST_WAIT", 0.02):
            result = create_post(driver, "Halo home", timeout=0.5)

        self.assertTrue(result.posted)
        self.assertEqual(home.clicked, 1)
        self.assertEqual(editor.text, "Halo home")

    def _composer_parts(self):
        prompt = FakeElement(
            text="Apa yang Anda pikirkan?",
            displayed=False,
            element_id="prompt-node",
        )
        editor = FakeElement(
            class_name="android.widget.EditText", element_id="editor-node"
        )
        button = FakeElement(
            text="Posting",
            content_desc="Posting",
            class_name="android.widget.Button",
            element_id="post-button",
        )
        return prompt, editor, button

    def test_create_post_taps_the_top_home_tab_to_reach_the_composer(self):
        # Newer phone layouts put the tab bar under the header
        prompt, editor, button = self._composer_parts()
        events = []

        class HomeTab(FakeElement):
            def click(self):
                super().click()
                events.append("home")
                prompt.displayed = True

        home = HomeTab(
            content_desc="Beranda, tab 2 dari 6",
            class_name="android.view.ViewGroup",
            element_id="home-tab",
        )
        home.location = {"x": 220, "y": 300}
        home.size = {"width": 160, "height": 130}

        class Recording(FakeDriver):
            def swipe(self, *args):
                super().swipe(*args)
                events.append("swipe")

        driver = Recording([home, prompt, editor, button])

        with mock.patch.object(facebook, "COMPOSER_FIRST_WAIT", 0.02):
            result = create_post(driver, "Halo atas", timeout=0.5)

        self.assertTrue(result.posted)
        self.assertEqual(home.clicked, 1)
        # One swipe reveals the hidden header first, then Home is tapped and
        # no further swipes happen because the composer is visible.
        self.assertEqual(events, ["swipe", "home"])
        self.assertEqual(editor.text, "Halo atas")

    def test_feed_card_mentioning_home_is_not_tapped(self):
        card = FakeElement(
            text="Beranda baru kami sudah buka!",
            element_id="feed-card",
        )
        card.location = {"x": 0, "y": 200}
        card.size = {"width": 1080, "height": 600}
        driver = FakeDriver([card])

        self.assertFalse(facebook._tap_home_tab(driver, logging.getLogger("test")))
        self.assertEqual(card.clicked, 0)

    def test_scroll_to_top_stops_once_the_target_is_visible(self):
        seen = {"swipes": 0}

        class Counting(FakeDriver):
            def swipe(self, *args):
                super().swipe(*args)
                seen["swipes"] += 1

        driver = Counting([])
        facebook._scroll_to_top(
            driver, logging.getLogger("test"), swipes=8, until=lambda _d: seen["swipes"] >= 3
        )
        self.assertEqual(len(driver.swipes), 3)

        driver = Counting([])
        seen["swipes"] = 0
        facebook._scroll_to_top(driver, logging.getLogger("test"), swipes=8)
        self.assertEqual(len(driver.swipes), 8)

    def test_create_post_scrolls_the_composer_into_view_on_device(self):
        prompt, editor, button = self._composer_parts()

        class UiScrollableDriver(FakeDriver):
            def swipe(self, *args):
                super().swipe(*args)  # swipes alone never reach the top

            def find_elements(self, by, value):
                if "UiScrollable" in value:
                    self.scripts.append(("uiscrollable", value))
                    prompt.displayed = True
                    return [prompt]
                return super().find_elements(by, value)

        driver = UiScrollableDriver([prompt, editor, button])

        with mock.patch.object(facebook, "COMPOSER_FIRST_WAIT", 0.02):
            result = create_post(driver, "Halo jauh", timeout=0.5)

        self.assertTrue(result.posted)
        self.assertEqual(editor.text, "Halo jauh")
        searches = [args for name, args in driver.scripts if name == "uiscrollable"]
        self.assertEqual(len(searches), 1)
        self.assertIn("scrollIntoView", searches[0])
        self.assertIn("Apa yang Anda pikirkan", searches[0])
        self.assertNotIn("\\", searches[0])
        # The deep-link recovery was not needed
        self.assertEqual(opened_urls(driver), [])

    def test_create_post_scrolls_the_feed_when_the_composer_is_off_screen(self):
        prompt = FakeElement(
            text="What's on your mind, Tester?",
            displayed=False,
            element_id="prompt-node",
        )
        editor = FakeElement(
            class_name="android.widget.EditText", element_id="editor-node"
        )
        button = FakeElement(
            text="Post",
            content_desc="Post",
            class_name="android.widget.Button",
            element_id="post-button",
        )

        class RevealAfterSwipe(FakeDriver):
            def swipe(self, start_x, start_y, end_x, end_y, duration):
                super().swipe(start_x, start_y, end_x, end_y, duration)
                prompt.displayed = True

        driver = RevealAfterSwipe([prompt, editor, button])

        with mock.patch.object(facebook, "COMPOSER_FIRST_WAIT", 0.02):
            result = create_post(driver, "Halo scroll", timeout=0.5)

        self.assertTrue(result.posted)
        self.assertTrue(driver.swipes)
        self.assertEqual(editor.text, "Halo scroll")

    def test_create_post_dismisses_a_popup_covering_the_composer(self):
        prompt = FakeElement(
            text="Apa yang Anda pikirkan?",
            displayed=False,
            element_id="prompt-node",
        )
        editor = FakeElement(
            class_name="android.widget.EditText", element_id="editor-node"
        )
        button = FakeElement(
            text="Posting",
            content_desc="Posting",
            class_name="android.widget.Button",
            element_id="post-button",
        )

        class DismissPopup(FakeElement):
            def click(self):
                super().click()
                prompt.displayed = True

        popup = DismissPopup(text="Nanti", element_id="popup-node")
        driver = FakeDriver([popup, prompt, editor, button])

        with mock.patch.object(facebook, "COMPOSER_FIRST_WAIT", 0.02):
            result = create_post(driver, "Halo popup", timeout=0.5)

        self.assertTrue(result.posted)
        self.assertEqual(popup.clicked, 1)
        self.assertEqual(editor.text, "Halo popup")

    def test_create_post_wakes_the_screen_before_opening_facebook(self):
        elements, _refs = build_composer_elements()
        driver = FakeDriver(elements)

        create_post(driver, "Halo bangun")

        self.assertEqual(driver.keycodes[0], facebook.KEYCODE_WAKEUP)

    def test_create_post_retries_once_before_submitting(self):
        prompt = FakeElement(
            text="Apa yang Anda pikirkan?",
            displayed=False,
            element_id="prompt-node",
        )
        editor = FakeElement(
            class_name="android.widget.EditText", element_id="editor-node"
        )
        button = FakeElement(
            text="Posting",
            content_desc="Posting",
            class_name="android.widget.Button",
            element_id="post-button",
        )

        class FeedOnSecondLaunch(FakeDriver):
            def __init__(self, elements, **kwargs):
                super().__init__(elements, **kwargs)
                self.launches = 0

            def activate_app(self, package):
                super().activate_app(package)
                self.launches += 1
                if self.launches >= 2:
                    prompt.displayed = True

        driver = FeedOnSecondLaunch([prompt, editor, button])

        with mock.patch.object(facebook, "COMPOSER_FIRST_WAIT", 0.02):
            result = create_post(driver, "Halo retry", timeout=0.1)

        self.assertTrue(result.posted)
        self.assertEqual(driver.activated, ["com.facebook.katana"] * 2)
        self.assertEqual(editor.text, "Halo retry")

    def test_create_post_does_not_retry_after_reaching_the_post_button(self):
        class Stubborn(FakeElement):
            def click(self):
                raise RuntimeError("element is not clickable")

        prompt = FakeElement(text="Apa yang Anda pikirkan?", element_id="prompt-node")
        editor = FakeElement(
            class_name="android.widget.EditText", element_id="editor-node"
        )
        button = Stubborn(
            text="Posting",
            content_desc="Posting",
            class_name="android.widget.Button",
            element_id="post-button",
        )
        driver = FakeDriver([prompt, editor, button])
        driver.script_error = RuntimeError("no gestures")

        with self.assertRaises(FacebookAutomationError):
            create_post(driver, "Halo sekali", timeout=0.1)

        self.assertEqual(driver.activated, ["com.facebook.katana"])

    def test_create_post_reports_the_device_context_on_failure(self):
        class ContextDriver(FakeDriver):
            current_package = "com.facebook.katana"
            current_activity = ".LoginActivity"

            def is_locked(self):
                return True

        driver = ContextDriver([])
        driver.page_source = (
            "<hierarchy><node text='Masuk ke Facebook' /></hierarchy>"
        )

        with mock.patch.object(facebook, "COMPOSER_FIRST_WAIT", 0.02):
            with self.assertRaises(FacebookAutomationError) as ctx:
                create_post(driver, "Halo konteks", timeout=0.05)

        message = str(ctx.exception)
        self.assertIn("current_activity=.LoginActivity", message)
        self.assertIn("locked=True", message)
        self.assertIn("Masuk ke Facebook", message)

    def test_create_post_raises_when_composer_is_missing(self):
        elements, _refs = build_composer_elements(with_prompt=False)
        driver = FakeDriver(elements)

        with self.assertRaises(FacebookAutomationError) as ctx:
            create_post(driver, "Halo", timeout=0.05)

        self.assertIn("post composer", str(ctx.exception))

    def test_create_post_raises_when_post_button_is_missing(self):
        elements, _refs = build_composer_elements(with_button=False)
        driver = FakeDriver(elements)

        with self.assertRaises(FacebookAutomationError) as ctx:
            create_post(driver, "Halo", timeout=0.05)

        self.assertIn("Post button", str(ctx.exception))

    def test_create_post_wraps_driver_errors(self):
        class BrokenActivateDriver(FakeDriver):
            def activate_app(self, package):
                raise RuntimeError("app not installed")

        with self.assertRaises(FacebookAutomationError) as ctx:
            create_post(BrokenActivateDriver([]), "Halo", timeout=0.1)

        self.assertIn("app not installed", str(ctx.exception))
        self.assertIsInstance(ctx.exception.__cause__, RuntimeError)

    def test_create_post_validates_arguments(self):
        driver = FakeDriver([])
        invalid_texts = ["", "   ", "\n\t", None, 123, "x" * 63207, "bad\x00text"]
        for post_text in invalid_texts:
            with self.subTest(post_text=str(post_text)[:20]):
                with self.assertRaises(ValueError):
                    create_post(driver, post_text, timeout=0.1)

        for delay_range in [(7, 3), (-1, 5), (3,), "ab"]:
            with self.subTest(delay_range=delay_range):
                with self.assertRaises(ValueError):
                    create_post(
                        driver,
                        "Halo",
                        delay_range=delay_range,
                        timeout=0.1,
                    )

        for timeout in (0, -1):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    create_post(driver, "Halo", timeout=timeout)

    def test_create_post_default_random_delay_is_between_3_and_7_seconds(self):
        elements, _refs = build_composer_elements()
        driver = FakeDriver(elements)

        with mock.patch.object(facebook.random, "uniform", return_value=5.0) as uniform:
            result = create_post(driver, "Halo")

        self.assertTrue(result.posted)
        for call in uniform.call_args_list:
            self.assertEqual(call, mock.call(3.0, 7.0))
        self.assertGreaterEqual(self.sleep.call_args_list.count(mock.call(5.0)), 4)


class CommentVerificationTests(unittest.TestCase):
    XML_WITH_COMMENT = (
        '<hierarchy><android.widget.Button text="Ketawa karena konten lucu" '
        'content-desc="" /></hierarchy>'
    )
    XML_WITHOUT = '<hierarchy><android.widget.Button text="lucu" /></hierarchy>'

    def test_visible_comment_passes(self):
        driver = FakeDriver([])
        driver.page_source = self.XML_WITH_COMMENT

        facebook._verify_comment_posted(
            driver, "Ketawa karena konten lucu", logging.getLogger("t"), timeout=0
        )

    def test_comment_not_in_list_raises(self):
        driver = FakeDriver([])
        driver.page_source = self.XML_WITHOUT

        with self.assertRaises(FacebookAutomationError) as ctx:
            facebook._verify_comment_posted(
                driver, "Ketawa karena konten lucu", logging.getLogger("t"), timeout=0
            )
        self.assertIn("did not appear", str(ctx.exception))

    def test_comment_keeps_the_unconfirmed_type_for_the_caller(self):
        import errors

        driver = FakeDriver([])
        with mock.patch(
            "facebook._submit_post_comment",
            side_effect=errors.UnconfirmedActionError("sent but not visible"),
        ), mock.patch("facebook._capture_failure_artifacts", return_value="dump.xml"):
            with self.assertRaises(errors.UnconfirmedActionError):
                comment_on_post(driver, "https://www.facebook.com/x/posts/1", "Halo",
                                delay_range=(0, 0), timeout=0.1)

    def test_unreadable_screen_skips_the_check(self):
        driver = FakeDriver([])
        driver.page_source = None  # the screen cannot be read

        facebook._verify_comment_posted(
            driver, "Ketawa karena konten lucu", logging.getLogger("t"), timeout=0
        )


class SessionLostTests(unittest.TestCase):
    def test_dead_session_is_reported_instead_of_a_url_error(self):
        import errors

        driver = FakeDriver([])

        def dead(script, args=None):
            raise Exception("invalid session id: A session is either terminated or not started")

        driver.execute_script = dead

        with self.assertRaises(errors.SessionLostError) as ctx:
            facebook._open_url(driver, "https://www.facebook.com/photo/?fbid=1", "com.facebook.katana", logging.getLogger("t"))
        self.assertIn("session", str(ctx.exception))


class AppChooserTests(unittest.TestCase):
    def test_open_with_sheet_is_resolved_to_the_facebook_entry(self):
        class Entry(FakeElement):
            clicked = 0

            def click(self):
                self.clicked += 1

        class ChoosesOnTap(FakeElement):
            """Tapping 'Sekali ini saja' dismisses the chooser sheet."""

            def __init__(self, live, **kwargs):
                super().__init__(**kwargs)
                self.live = live

            def click(self):
                self.live[:] = [e for e in self.live if e.text != "Buka dengan"]

        title = FakeElement(text="Buka dengan")
        entry = Entry(text="Facebook", class_name="android.widget.TextView")
        driver = FakeDriver([title, entry])
        driver.elements.append(
            ChoosesOnTap(driver.elements, text="Sekali ini saja",
                         class_name="android.widget.Button")
        )

        self.assertTrue(
            facebook._dismiss_app_chooser(driver, logging.getLogger("t"), timeout=0.1)
        )
        self.assertEqual(entry.clicked, 0)

    def test_disabled_just_once_button_is_enabled_by_picking_facebook_first(self):
        # Seen on a second S10: nothing is highlighted, "Sekali ini saja" is
        # disabled until the Facebook entry is tapped.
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
                    driver.elements[:] = []  # the sheet closes

        once = OnceButton(text="Sekali ini saja", class_name="android.widget.Button")

        class Entry(FakeElement):
            def click(self):
                self.clicked += 1
                once.enabled_now = True

        entry = Entry(text="Facebook", class_name="android.widget.TextView")
        driver.elements = [title, entry, once]

        with mock.patch.object(facebook.time, "sleep"):
            self.assertTrue(facebook._dismiss_app_chooser(driver, logging.getLogger("t"), timeout=0.1))

        self.assertEqual(entry.clicked, 1)
        self.assertEqual(once.clicked, 1)
        self.assertEqual(driver.elements, [])

    def test_no_chooser_means_no_tap_and_no_wait_error(self):
        driver = FakeDriver([])

        self.assertFalse(
            facebook._dismiss_app_chooser(driver, logging.getLogger("t"), timeout=0.1)
        )

    def test_chooser_without_facebook_entry_raises_and_goes_back(self):
        title = FakeElement(text="Buka dengan")
        driver = FakeDriver([title])

        with self.assertRaises(FacebookAutomationError):
            facebook._dismiss_app_chooser(driver, logging.getLogger("t"), timeout=0.1)
        self.assertEqual(driver.keycodes, [facebook.KEYCODE_BACK])


class TypedTextVerificationTests(unittest.TestCase):
    URL = "https://www.facebook.com/example/posts/1234567890"

    def test_truncated_field_text_is_not_sent(self):
        class ReplacingEditor(FakeElement):
            def send_keys(self, value):
                # Reproduces the bug: the field keeps only the last word.
                self.text = value.split()[-1] if value.split() else value

        editor = ReplacingEditor(class_name="android.widget.AutoCompleteTextView")
        send = SubmitOnClickElement(
            editor, text="Kirim", content_desc="Kirim",
            class_name="android.widget.Button",
        )
        driver = FakeDriver([editor, send])

        with mock.patch("humanize.time.sleep"):
            with self.assertRaises(FacebookAutomationError) as ctx:
                facebook._submit_post_comment(
                    driver, self.URL, "Ketawa karena konten lucu", "com.facebook.katana",
                    0.1, 0, 0, logging.getLogger("t"), action="comment",
                )

        self.assertIn("nothing was sent", str(ctx.exception))
        self.assertEqual(send.clicked, 0)

    def test_normalize_typed_ignores_whitespace_differences(self):
        self.assertEqual(
            facebook._normalize_typed("Halo  dunia\n"), facebook._normalize_typed("Halo dunia")
        )


class CommentEditorClassTests(unittest.TestCase):
    def test_reel_comment_field_is_an_autocomplete_text_view(self):
        # Reel comments sheet: "Tulis komentar..." is an AutoCompleteTextView.
        field = FakeElement(
            class_name="android.widget.AutoCompleteTextView",
            content_desc="Tulis komentar...",
        )
        driver = FakeDriver([field])

        found = facebook._find_displayed(driver, facebook._comment_editor_locators())

        self.assertIs(found, field)


class SendDetectionTests(unittest.TestCase):
    def setUp(self):
        patcher = mock.patch("facebook.time.sleep")
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_placeholder_in_an_empty_field_counts_as_sent(self):
        editor = FakeElement(class_name="android.widget.AutoCompleteTextView", text="Tulis komentar...")
        driver = FakeDriver([editor])

        self.assertTrue(facebook._comment_sent(driver, editor, logging.getLogger("t"), "foto yang bagus sekali"))

    def test_field_still_holding_the_comment_is_not_sent(self):
        editor = FakeElement(class_name="android.widget.AutoCompleteTextView", text="foto yang bagus sekali")
        driver = FakeDriver([editor])

        self.assertFalse(facebook._comment_sent(driver, editor, logging.getLogger("t"), "foto yang bagus sekali"))

    def test_successful_send_tap_is_not_followed_by_a_second_tap_or_enter(self):
        editor = FakeElement(class_name="android.widget.AutoCompleteTextView", text="foto yang bagus sekali")

        class ClearsToPlaceholder(FakeElement):
            def click(self):
                self.clicked += 1
                editor.text = "Tulis komentar..."

        send = ClearsToPlaceholder(text="Kirim", content_desc="Kirim", class_name="android.widget.Button")
        driver = FakeDriver([editor, send])

        with mock.patch.object(facebook, "_tap_center") as tap_center:
            method = facebook._submit_comment(driver, editor, logging.getLogger("t"), "foto yang bagus sekali")

        self.assertEqual(method, "Kirim")
        self.assertEqual(send.clicked, 1)
        tap_center.assert_not_called()
        self.assertNotIn(facebook.KEYCODE_ENTER, driver.keycodes)


class CommentSortMenuTests(unittest.TestCase):
    def _menu(self):
        return [
            FakeElement(text="Paling relevan", class_name="android.widget.TextView"),
            FakeElement(text="Terbaru", class_name="android.widget.TextView"),
            FakeElement(text="Semua komentar", class_name="android.widget.TextView"),
        ]

    def test_open_sort_menu_is_closed_with_back(self):
        driver = FakeDriver(self._menu())
        driver.press_keycode = lambda code: (driver.keycodes.append(code), setattr(driver, "elements", []))

        closed = facebook._dismiss_comment_sort_menu(driver, logging.getLogger("t"))

        self.assertTrue(closed)
        self.assertEqual(driver.keycodes, [facebook.KEYCODE_BACK])

    def test_no_sort_menu_means_nothing_is_pressed(self):
        driver = FakeDriver([])

        self.assertFalse(facebook._dismiss_comment_sort_menu(driver, logging.getLogger("t")))
        self.assertEqual(driver.keycodes, [])

    def test_bottom_bar_is_not_tapped_while_sort_menu_is_open(self):
        driver = FakeDriver(self._menu())
        driver.press_keycode = lambda code: None  # menu stays open

        with mock.patch("facebook._tap_ratio") as tap_ratio:
            result = facebook._tap_bottom_comment_bar(
                driver, 1.0, 0.0, 0.0, logging.getLogger("t")
            )

        self.assertIsNone(result)
        tap_ratio.assert_not_called()


class CommentSentTests(unittest.TestCase):
    def test_stale_editor_with_text_still_on_screen_is_not_sent(self):
        class StaleEditor:
            def is_displayed(self):
                raise RuntimeError("stale element")

            def get_attribute(self, name):
                raise RuntimeError("stale element")

        live = FakeElement(class_name="android.widget.EditText", text="Halo")
        driver = FakeDriver([live])

        with mock.patch("facebook.time.sleep"):
            sent = facebook._comment_sent(driver, StaleEditor(), logging.getLogger("t"))

        self.assertFalse(sent)

    def test_composer_closed_counts_as_sent(self):
        editor = FakeElement(class_name="android.widget.EditText", displayed=False)
        driver = FakeDriver([])

        with mock.patch("facebook.time.sleep"):
            sent = facebook._comment_sent(driver, editor, logging.getLogger("t"))

        self.assertTrue(sent)


class CommentOnPostTests(unittest.TestCase):
    URL = "https://www.facebook.com/example/posts/1234567890"

    def setUp(self):
        sleep_patcher = mock.patch.object(facebook.time, "sleep")
        self.sleep = sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)

    def test_comment_dry_run_types_checks_and_clears_without_sending(self):
        elements, refs = build_comment_elements()
        driver = FakeDriver(elements)

        result = comment_on_post(driver, self.URL, "Nice post!", dry_run=True)

        self.assertEqual(result.status, facebook.STATUS_DRY_RUN)
        self.assertFalse(result.commented)
        self.assertEqual(refs["send_button"].clicked, 0)
        self.assertEqual(refs["editor"].text, "")
        self.assertNotIn(66, driver.keycodes)

    def test_comment_on_post_happy_path(self):
        elements, refs = build_comment_elements()
        driver = FakeDriver(elements)

        result = comment_on_post(driver, self.URL, "Nice post!")

        self.assertEqual(result.status, facebook.STATUS_COMMENTED)
        self.assertTrue(result.commented)
        self.assertEqual(result.target_url, self.URL)
        self.assertEqual(result.comment_text, "Nice post!")
        self.assertEqual(result.button_text, "Send")
        self.assertEqual(refs["editor"].text, "Nice post!")
        self.assertEqual(refs["send_button"].clicked, 1)
        self.assertEqual(refs["comment_button"].clicked, 0)
        # Facebook links go straight to its link handler (no "Open with" sheet).
        self.assertEqual(
            driver.scripts[0],
            (
                "mobile: startActivity",
                {
                    "component": "com.facebook.katana/.IntentUriHandler",
                    "action": "android.intent.action.VIEW",
                    "uri": self.URL,
                    "flags": "0x10008000",
                    "wait": True,
                },
            ),
        )

    def test_comment_opens_the_comment_box_when_editor_is_hidden(self):
        elements, refs = build_comment_elements(editor_visible=False)
        driver = FakeDriver(elements)

        result = comment_on_post(driver, self.URL, "Halo")

        self.assertTrue(result.commented)
        self.assertEqual(refs["comment_button"].clicked, 1)
        self.assertEqual(refs["editor"].text, "Halo")
        self.assertEqual(refs["send_button"].clicked, 1)

    def test_comment_accepts_fb_deep_link(self):
        elements, _refs = build_comment_elements()
        driver = FakeDriver(elements)
        deep_link = "fb://post/1234567890"

        result = comment_on_post(driver, deep_link, "Halo")

        self.assertEqual(result.target_url, deep_link)
        self.assertEqual(opened_urls(driver)[0], deep_link)

    def test_comment_strips_the_locale_from_group_photo_urls(self):
        url = (
            "https://www.facebook.com/photo/?fbid=2593531931169247"
            "&set=g.723801920258683&locale=ka_GE"
        )
        elements, _refs = build_comment_elements()
        driver = FakeDriver(elements)

        result = comment_on_post(driver, url, "Halo grup")

        self.assertNotIn("locale=", result.target_url)
        self.assertIn("fbid=2593531931169247", result.target_url)
        self.assertIn("set=g.723801920258683", result.target_url)
        self.assertEqual(opened_urls(driver)[0], result.target_url)

    def test_comment_canonicalizes_a_photo_url_without_trailing_slash(self):
        url = (
            "https://www.facebook.com/photo?fbid=3324676784385311"
            "&set=a.319761124876907"
        )
        elements, _refs = build_comment_elements()
        driver = FakeDriver(elements)

        result = comment_on_post(driver, url, "Halo foto")

        self.assertIn("/photo/?fbid=3324676784385311", result.target_url)

    def test_comment_wakes_the_screen_before_opening_the_url(self):
        elements, _refs = build_comment_elements()
        driver = FakeDriver(elements)

        comment_on_post(driver, self.URL, "Halo")

        self.assertEqual(driver.keycodes[0], facebook.KEYCODE_WAKEUP)

    def test_reel_closes_the_next_reel_pill_before_commenting(self):
        editor = FakeElement(
            class_name="android.widget.EditText", displayed=False
        )
        close = FakeElement(
            content_desc="Tutup pill",
            class_name="android.widget.Button",
        )

        class DismissOnClick(FakeElement):
            def click(self):
                super().click()
                self.displayed = False

        close = DismissOnClick(
            content_desc="Tutup pill",
            class_name="android.widget.Button",
        )
        comment = RevealOnClickElement(
            editor,
            content_desc="382 komentar",
            class_name="android.widget.Button",
        )
        send = SubmitOnClickElement(
            editor,
            text="Kirim",
            content_desc="Kirim",
            class_name="android.widget.Button",
        )
        driver = FakeDriver([close, comment, editor, send])

        result = comment_on_post(
            driver, "https://www.facebook.com/reel/1141374371716975", "Halo reel"
        )

        self.assertTrue(result.commented)
        self.assertEqual(close.clicked, 1)
        self.assertFalse(close.displayed)
        self.assertEqual(comment.clicked, 1)
        self.assertEqual(editor.text, "Halo reel")
        self.assertEqual(send.clicked, 1)

    def test_comment_taps_a_counted_comment_button(self):
        editor = FakeElement(
            class_name="android.widget.EditText", displayed=False
        )
        button = RevealOnClickElement(
            editor,
            content_desc="Komentar, 4 komentar",
            class_name="android.widget.Button",
        )
        send = SubmitOnClickElement(
            editor,
            text="Kirim",
            content_desc="Kirim",
            class_name="android.widget.Button",
        )
        driver = FakeDriver([button, editor, send])

        result = comment_on_post(driver, self.URL, "Halo hitung")

        self.assertTrue(result.commented)
        self.assertEqual(button.clicked, 1)
        self.assertEqual(editor.text, "Halo hitung")
        self.assertEqual(send.clicked, 1)

    def test_comment_never_taps_a_reply_button_on_someone_elses_comment(self):
        # The reel comments sheet shows "Balas" on every comment row; tapping
        # it replies to that comment instead of the post.
        labels = {
            (facebook.BY_ANDROID_UIAUTOMATOR, 'new UiSelector().text("Balas")'),
            (facebook.BY_ANDROID_UIAUTOMATOR, 'new UiSelector().text("Reply")'),
        }
        for locator in facebook._comment_button_locators():
            self.assertNotIn(locator, labels)

    def test_comment_refuses_to_send_into_reply_mode_composer(self):
        editor = FakeElement(class_name="android.widget.EditText")
        banner = FakeElement(
            text="Membalas Helly Helarion · Batal",
            class_name="android.widget.TextView",
        )
        send = SubmitOnClickElement(
            editor, text="Kirim", content_desc="Kirim",
            class_name="android.widget.Button",
        )
        driver = FakeDriver([banner, editor, send])

        with self.assertRaises(FacebookAutomationError) as ctx:
            comment_on_post(driver, self.URL, "Halo", delay_range=(0, 0), timeout=0.1)

        self.assertIn("reply mode", str(ctx.exception))
        self.assertEqual(editor.text, "")
        self.assertEqual(send.clicked, 0)

    def test_comment_supports_indonesian_send_label(self):
        elements, refs = build_comment_elements(send_text="Kirim")
        driver = FakeDriver(elements)

        result = comment_on_post(driver, self.URL, "Halo")

        self.assertEqual(result.button_text, "Kirim")
        self.assertEqual(refs["send_button"].clicked, 1)

    def test_comment_sends_with_enter(self):
        elements, refs = build_comment_elements(with_send_button=False)

        class EnterDriver(FakeDriver):
            def press_keycode(self, keycode):
                super().press_keycode(keycode)
                if keycode == 66:
                    refs["editor"].text = ""

        driver = EnterDriver(elements)
        result = comment_on_post(driver, self.URL, "Halo")

        self.assertTrue(result.commented)
        self.assertEqual(result.button_text, "ENTER")
        self.assertIn(66, driver.keycodes)
        self.assertEqual(refs["editor"].text, "")

    def test_comment_falls_back_to_ime_when_enter_does_not_send(self):
        elements, refs = build_comment_elements(with_send_button=False)

        class ImeDriver(FakeDriver):
            def execute_script(self, script, args=None):
                if script == "mobile: performEditorAction":
                    refs["editor"].text = ""
                return super().execute_script(script, args)

        driver = ImeDriver(elements)
        result = comment_on_post(driver, self.URL, "Halo")

        self.assertEqual(result.button_text, "IME_SEND")
        self.assertIn(66, driver.keycodes)
        self.assertIn(
            ("mobile: performEditorAction", {"action": "send"}),
            driver.scripts,
        )
        self.assertEqual(refs["editor"].text, "")

    def test_comment_raises_when_nothing_sends(self):
        elements, refs = build_comment_elements(with_send_button=False)
        driver = FakeDriver(elements)

        with self.assertRaises(FacebookAutomationError) as ctx:
            comment_on_post(driver, self.URL, "Halo")

        self.assertIn("not sent", str(ctx.exception))
        self.assertEqual(refs["editor"].text, "Halo")

    def test_comment_preserves_multiline_text(self):
        elements, refs = build_comment_elements()
        driver = FakeDriver(elements)
        text = "Baris 1\nBaris 2\n#farm"

        comment_on_post(driver, self.URL, text)

        self.assertEqual(refs["editor"].text, text)

    def test_comment_raises_when_url_cannot_be_opened(self):
        driver = FakeDriver([])
        driver.script_error = RuntimeError("no app link")

        with self.assertRaises(FacebookAutomationError) as ctx:
            comment_on_post(driver, self.URL, "Halo")

        self.assertIn("Could not open", str(ctx.exception))
        self.assertIn("com.facebook.katana", str(ctx.exception))

    def test_comment_raises_when_facebook_is_not_in_foreground(self):
        elements, _refs = build_comment_elements()
        driver = FakeDriver(elements, app_state=3)

        with self.assertRaises(FacebookAutomationError) as ctx:
            comment_on_post(driver, self.URL, "Halo", timeout=0.05)

        self.assertIn("foreground", str(ctx.exception))

    def test_comment_raises_when_comment_box_is_missing(self):
        driver = FakeDriver([FakeElement(text="Something else")])

        with self.assertRaises(FacebookAutomationError) as ctx:
            comment_on_post(driver, self.URL, "Halo", timeout=0.05)

        self.assertIn("comment button", str(ctx.exception))

    def test_comment_validates_arguments(self):
        driver = FakeDriver([])
        invalid_urls = [
            "",
            "   ",
            "www.facebook.com/post",
            "ftp://facebook.com/post",
            "https://",
            "fb://",
            None,
            123,
            "h" * 2049,
        ]
        for url in invalid_urls:
            with self.subTest(url=str(url)[:30]):
                with self.assertRaises(ValueError):
                    comment_on_post(driver, url, "Halo", timeout=0.1)

        invalid_comments = ["", "   ", "\n\t", None, 123, "x" * 8001, "bad\x00text"]
        for text in invalid_comments:
            with self.subTest(comment=str(text)[:20]):
                with self.assertRaises(ValueError):
                    comment_on_post(driver, self.URL, text, timeout=0.1)

        for delay_range in [(7, 3), (-1, 5), (3,), "ab"]:
            with self.subTest(delay_range=delay_range):
                with self.assertRaises(ValueError):
                    comment_on_post(
                        driver,
                        self.URL,
                        "Halo",
                        delay_range=delay_range,
                        timeout=0.1,
                    )

        for timeout in (0, -1):
            with self.subTest(timeout=timeout):
                with self.assertRaises(ValueError):
                    comment_on_post(driver, self.URL, "Halo", timeout=timeout)

    def test_comment_default_random_delay_is_between_3_and_7_seconds(self):
        elements, _refs = build_comment_elements()
        driver = FakeDriver(elements)

        with mock.patch.object(facebook.random, "uniform", return_value=5.0) as uniform:
            result = comment_on_post(driver, self.URL, "Halo")

        self.assertTrue(result.commented)
        for call in uniform.call_args_list:
            self.assertEqual(call, mock.call(3.0, 7.0))
        self.assertGreaterEqual(self.sleep.call_args_list.count(mock.call(5.0)), 3)


class ReplyPostTests(unittest.TestCase):
    PHOTO_URL = (
        "https://www.facebook.com/photo/?fbid=10246249615517261"
        "&set=a.1480537136354"
    )
    GROUP_PHOTO_URL = (
        "https://www.facebook.com/photo/?fbid=3190028814519348"
        "&set=gm.2137678366788112&idorvanity=1755262315029721"
    )
    VIDEO_URL = (
        "https://www.facebook.com/KOMPAScom/videos/"
        "baca-selengkapnya-httpsnasionalkompascomread2026120805533031"
        "di-balik-kerusuhan-p/4718181941834400/"
    )

    def setUp(self):
        sleep_patcher = mock.patch.object(facebook.time, "sleep")
        self.sleep = sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)

    def test_reply_to_regular_post(self):
        elements, refs = build_comment_elements()
        driver = FakeDriver(elements)

        result = reply_to_post(
            driver,
            "https://www.facebook.com/permalink.php?story_fbid=123&id=456",
            "Halo",
            delay_range=(0, 0),
            timeout=0.1,
        )

        self.assertEqual(result.status, facebook.STATUS_REPLIED)
        self.assertTrue(result.done)
        self.assertEqual(result.action, "reply")
        self.assertEqual(refs["editor"].text, "Halo")
        self.assertEqual(refs["send_button"].clicked, 1)

    def test_reply_to_photo_group_photo_and_video_urls(self):
        urls = (
            self.PHOTO_URL,
            self.GROUP_PHOTO_URL,
            self.VIDEO_URL,
            "https://www.facebook.com/groups/123/posts/456/",
            "https://www.facebook.com/reel/9876543210/",
            "https://www.facebook.com/photo/?fbid=2593531931169247"
            "&set=g.723801920258683&locale=ka_GE",
            "fb://photo/?fbid=1234567890",
        )
        for url in urls:
            with self.subTest(url=url):
                elements, refs = build_comment_elements()
                driver = FakeDriver(elements)

                result = reply_to_post(
                    driver, url, "Balasan", delay_range=(0, 0), timeout=0.1
                )

                self.assertEqual(result.status, facebook.STATUS_REPLIED)
                self.assertNotIn("locale=", result.target_url)
                self.assertEqual(refs["editor"].text, "Balasan")
                self.assertIn(result.target_url, opened_urls(driver))

    def test_reply_taps_the_write_a_comment_placeholder(self):
        editor = FakeElement(
            class_name="android.widget.EditText", displayed=False
        )
        prompt = RevealOnClickElement(
            editor, text="Write a comment…"
        )
        send = SubmitOnClickElement(
            editor,
            text="Send",
            content_desc="Send",
            class_name="android.widget.Button",
        )
        driver = FakeDriver([prompt, editor, send])

        result = reply_to_post(
            driver, self.PHOTO_URL, "Halo foto", delay_range=(0, 0), timeout=0.1
        )

        self.assertEqual(result.status, facebook.STATUS_REPLIED)
        self.assertEqual(prompt.clicked, 1)
        self.assertEqual(editor.text, "Halo foto")
        self.assertEqual(send.clicked, 1)

    def test_reply_uses_an_appcompat_edittext(self):
        editor = FakeElement(
            class_name="androidx.appcompat.widget.AppCompatEditText",
            displayed=False,
        )
        prompt = RevealOnClickElement(editor, text="Write a comment…")
        send = SubmitOnClickElement(
            editor,
            text="Send",
            content_desc="Send",
            class_name="android.widget.Button",
        )
        driver = FakeDriver([prompt, editor, send])

        result = reply_to_post(
            driver, self.VIDEO_URL, "Halo appcompat", delay_range=(0, 0), timeout=0.1
        )

        self.assertEqual(result.status, facebook.STATUS_REPLIED)
        self.assertEqual(editor.text, "Halo appcompat")
        self.assertEqual(send.clicked, 1)

    def test_reply_taps_the_bottom_comment_bar_as_a_last_resort(self):
        editor = FakeElement(
            class_name="android.widget.EditText", displayed=False
        )
        send = SubmitOnClickElement(
            editor,
            text="Send",
            content_desc="Send",
            class_name="android.widget.Button",
        )

        class RevealAtBottom(FakeDriver):
            def execute_script(self, script, args=None):
                super().execute_script(script, args)
                if script == "mobile: clickGesture" and (args or {}).get("y") == 2232:
                    editor.displayed = True
                return None

        driver = RevealAtBottom([editor, send])

        result = reply_to_post(
            driver, self.VIDEO_URL, "Halo bawah", delay_range=(0, 0), timeout=0.05
        )

        self.assertEqual(result.status, facebook.STATUS_REPLIED)
        self.assertEqual(editor.text, "Halo bawah")
        self.assertTrue(
            any(
                script == "mobile: clickGesture"
                and (args or {}).get("x") == 540
                and (args or {}).get("y") == 2232
                for script, args in driver.scripts
            )
        )

    def test_reply_uses_the_focused_prompt_when_no_edittext_appears(self):
        prompt = FakeElement(text="Write a comment…")
        send = SubmitOnClickElement(
            prompt,
            text="Send",
            content_desc="Send",
            class_name="android.widget.Button",
        )
        driver = FakeDriver([prompt, send])

        result = reply_to_post(
            driver, self.PHOTO_URL, "Halo prompt", delay_range=(0, 0), timeout=0.05
        )

        self.assertEqual(result.status, facebook.STATUS_REPLIED)
        self.assertEqual(prompt.text, "Halo prompt")
        self.assertEqual(send.clicked, 1)

    def test_reply_opens_the_comment_box_when_the_editor_is_hidden(self):
        elements, refs = build_comment_elements(editor_visible=False)
        driver = FakeDriver(elements)

        result = reply_to_post(
            driver, self.VIDEO_URL, "Halo video", delay_range=(0, 0), timeout=0.1
        )

        self.assertEqual(result.status, facebook.STATUS_REPLIED)
        self.assertEqual(refs["comment_button"].clicked, 1)
        self.assertEqual(refs["editor"].text, "Halo video")

    def test_reply_validates_arguments(self):
        driver = FakeDriver([])
        for text in ("", "   "):
            with self.subTest(text=text):
                with self.assertRaises(ValueError):
                    reply_to_post(driver, self.PHOTO_URL, text)
        with self.assertRaises(ValueError):
            reply_to_post(driver, "bukan-url", "Halo")
        with self.assertRaises(ValueError):
            reply_to_post(driver, self.PHOTO_URL, "Halo", timeout=0)

    def test_reply_default_random_delay_is_between_3_and_7_seconds(self):
        elements, _refs = build_comment_elements()
        driver = FakeDriver(elements)

        with mock.patch.object(facebook.random, "uniform", return_value=5.0) as uniform:
            result = reply_to_post(driver, self.PHOTO_URL, "Halo")

        self.assertTrue(result.done)
        for call in uniform.call_args_list:
            self.assertEqual(call, mock.call(3.0, 7.0))


class ReportPostTests(unittest.TestCase):
    URL = "https://www.facebook.com/example/posts/123"

    def setUp(self):
        sleep_patcher = mock.patch.object(facebook.time, "sleep")
        self.sleep = sleep_patcher.start()
        self.addCleanup(sleep_patcher.stop)

    def test_report_post_happy_path(self):
        confirmation = FakeElement(text="Thanks for reporting", displayed=False)
        submit = RevealOnClickElement(
            confirmation,
            text="Submit",
            content_desc="Submit",
            class_name="android.widget.Button",
            displayed=False,
            element_id="submit-node",
        )
        reason = RevealOnClickElement(
            submit, text="Spam", displayed=False, element_id="reason-node"
        )
        entry = RevealOnClickElement(
            reason, text="Report post", displayed=False, element_id="report-entry"
        )
        menu = RevealOnClickElement(
            entry,
            content_desc="More options",
            class_name="android.widget.ImageButton",
            element_id="post-menu",
        )
        driver = FakeDriver([menu, entry, reason, submit, confirmation])

        result = report_post(driver, self.URL, "spam", timeout=0.1)

        self.assertEqual(result.action, "report")
        self.assertEqual(result.status, facebook.STATUS_REPORTED)
        self.assertTrue(result.done)
        self.assertEqual(result.button_text, "Thanks for reporting")
        self.assertEqual(menu.clicked, 1)
        self.assertEqual(entry.clicked, 1)
        self.assertEqual(reason.clicked, 1)
        self.assertEqual(submit.clicked, 1)

    def test_report_post_accepts_indonesian_labels(self):
        confirmation = FakeElement(text="Terima kasih telah melaporkan", displayed=False)
        submit = RevealOnClickElement(
            confirmation,
            text="Kirim",
            content_desc="Kirim",
            class_name="android.widget.Button",
            displayed=False,
        )
        reason = RevealOnClickElement(submit, text="Spam", displayed=False)
        entry = RevealOnClickElement(
            reason, text="Laporkan postingan", displayed=False
        )
        menu = RevealOnClickElement(
            entry,
            content_desc="Opsi lainnya",
            class_name="android.widget.ImageButton",
        )
        driver = FakeDriver([menu, entry, reason, submit, confirmation])

        result = report_post(driver, self.URL, "spam", timeout=0.1)

        self.assertEqual(result.status, facebook.STATUS_REPORTED)
        self.assertEqual(result.button_text, "Terima kasih telah melaporkan")

    def test_report_post_returns_already_reported(self):
        already = FakeElement(text="You reported this post")
        driver = FakeDriver([already])

        result = report_post(driver, self.URL, "spam", timeout=0.1)

        self.assertEqual(result.status, facebook.STATUS_ALREADY_REPORTED)
        self.assertTrue(result.done)
        self.assertEqual(result.button_text, "You reported this post")

    def test_report_post_opens_the_report_scope_when_asked(self):
        confirmation = FakeElement(text="Thanks for reporting", displayed=False)
        submit = RevealOnClickElement(
            confirmation,
            text="Submit",
            class_name="android.widget.Button",
            displayed=False,
        )
        reason = RevealOnClickElement(submit, text="Spam", displayed=False)
        scope = RevealOnClickElement(
            reason, text="Report to Facebook", displayed=False
        )
        entry = RevealOnClickElement(
            scope, text="Report post", displayed=False
        )
        menu = RevealOnClickElement(entry, content_desc="More options")
        driver = FakeDriver([menu, entry, scope, reason, submit, confirmation])

        result = report_post(driver, self.URL, "spam", timeout=0.1)

        self.assertEqual(result.status, facebook.STATUS_REPORTED)
        self.assertEqual(scope.clicked, 1)

    def test_report_post_raises_when_the_post_menu_is_missing(self):
        driver = FakeDriver([])

        with self.assertRaises(FacebookAutomationError) as ctx:
            report_post(driver, self.URL, "spam", timeout=0.05)

        self.assertIn("post menu", str(ctx.exception))

    def test_report_post_raises_when_the_reason_is_missing(self):
        reason = FakeElement(text="Harassment", displayed=False)
        entry = RevealOnClickElement(reason, text="Report post", displayed=False)
        menu = RevealOnClickElement(entry, content_desc="More options")
        driver = FakeDriver([menu, entry, reason])

        with self.assertRaises(FacebookAutomationError) as ctx:
            report_post(driver, self.URL, "spam", timeout=0.05)

        self.assertIn("report reason 'spam'", str(ctx.exception))

    def test_report_post_raises_without_confirmation(self):
        submit = FakeElement(
            text="Submit",
            class_name="android.widget.Button",
            displayed=False,
        )
        reason = RevealOnClickElement(submit, text="Spam", displayed=False)
        entry = RevealOnClickElement(reason, text="Report post", displayed=False)
        menu = RevealOnClickElement(entry, content_desc="More options")
        driver = FakeDriver([menu, entry, reason, submit])

        with self.assertRaises(FacebookAutomationError) as ctx:
            report_post(driver, self.URL, "spam", timeout=0.05)

        self.assertIn("did not reach a confirmation", str(ctx.exception))

    def test_report_reel_scrolls_to_the_support_entry_and_confirms(self):
        confirmation = FakeElement(
            text="Terima kasih sudah memberi tahu kami", displayed=False
        )
        reason = RevealOnClickElement(
            confirmation, text="Saya tidak ingin melihat ini", displayed=False
        )
        entry = FakeElement(
            content_desc="Cari dukungan atau laporkan reel, Laporkan ke Facebook",
            class_name="android.widget.Button",
            displayed=False,
        )
        menu = FakeElement(
            content_desc="Opsi lainnya",
            class_name="android.widget.Button",
        )

        class RevealOnSwipe(FakeDriver):
            def swipe(self, *args):
                super().swipe(*args)
                entry.displayed = True
                reason.displayed = True

        driver = RevealOnSwipe([menu, entry, reason, confirmation])

        result = report_post(
            driver,
            "https://www.facebook.com/reel/1141374371716975",
            "spam",
            timeout=0.2,
        )

        self.assertEqual(result.status, facebook.STATUS_REPORTED)
        self.assertEqual(result.button_text, "Terima kasih sudah memberi tahu kami")
        self.assertEqual(menu.clicked, 1)
        self.assertGreaterEqual(len(driver.swipes), 1)
        self.assertEqual(entry.clicked, 1)
        self.assertEqual(reason.clicked, 1)

    def test_report_post_validates_arguments(self):
        driver = FakeDriver([])
        for reason in ("", "   "):
            with self.subTest(reason=reason):
                with self.assertRaises(ValueError):
                    report_post(driver, self.URL, reason)
        with self.assertRaises(ValueError):
            report_post(driver, self.URL, "x" * 81)
        with self.assertRaises(ValueError):
            report_post(driver, "bukan-url", "spam")
        with self.assertRaises(ValueError):
            report_post(driver, self.URL, "spam", timeout=0)

    def test_report_post_accepts_a_custom_reason_label(self):
        confirmation = FakeElement(text="Thanks for reporting", displayed=False)
        submit = RevealOnClickElement(
            confirmation, text="Submit", class_name="android.widget.Button",
            displayed=False,
        )
        reason = RevealOnClickElement(
            submit, text="Something else", displayed=False
        )
        entry = RevealOnClickElement(reason, text="Report post", displayed=False)
        menu = RevealOnClickElement(entry, content_desc="More options")
        driver = FakeDriver([menu, entry, reason, submit, confirmation])

        result = report_post(driver, self.URL, "Something else", timeout=0.1)

        self.assertEqual(result.status, facebook.STATUS_REPORTED)


if __name__ == "__main__":
    unittest.main()


ACCOUNT_LIST_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0" width="1080" height="2280">
  <android.widget.Button content-desc="Tutup" clickable="true" bounds="[477,1037][603,1079]" />
  <android.view.ViewGroup content-desc="Jerry Atma" clickable="true" bounds="[53,1237][1027,1406]" />
  <android.view.ViewGroup content-desc="Bernard Algozhali, 3 notifikasi" clickable="true" bounds="[53,1406][1027,1585]" />
  <android.view.ViewGroup content-desc="Mira Angelitha, 3 notifikasi" clickable="true" bounds="[53,1585][1027,1764]" />
  <android.view.ViewGroup content-desc="Pinehas Asdar, 1 notifikasi" clickable="true" bounds="[53,1764][1027,1943]" />
  <android.widget.Button content-desc="Login ke akun lain" clickable="true" bounds="[53,1943][1027,2112]" />
  <android.view.ViewGroup content-desc="Akun lainnya" clickable="false" bounds="[390,1109][690,1187]" />
</hierarchy>
"""

HOME_XML = """<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0" width="1080" height="2280">
  <android.widget.Button content-desc="Menu" clickable="true" bounds="[11,108][127,224]" />
</hierarchy>
"""


def switcher_xml(active):
    """The profile switcher sheet: active profile card + "Akun lainnya" row."""

    return f"""<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>
<hierarchy rotation="0" width="1080" height="2280">
  <android.widget.Button content-desc="Tutup" clickable="true" bounds="[477,785][603,827]" />
  <android.view.ViewGroup content-desc="{active}" clickable="true" bounds="[42,869][1038,1038]">
    <android.view.ViewGroup text="{active}" clickable="false" bounds="[221,924][454,982]" />
  </android.view.ViewGroup>
  <android.widget.Button content-desc="Buat Halaman Facebook" clickable="true" bounds="[42,1038][1038,1207]" />
  <android.widget.Button content-desc="Akun lainnyaTitik merah dengan notifikasi baru" clickable="true" bounds="[42,1207][1038,1376]">
    <android.view.ViewGroup text="Akun lainnya" clickable="false" bounds="[221,1262][486,1320]" />
  </android.widget.Button>
</hierarchy>
"""


class StepElement(FakeElement):
    """Element that advances the fake app to the next screen when tapped."""

    def __init__(self, on_click=None, **kwargs):
        super().__init__(**kwargs)
        self.on_click = on_click

    def click(self):
        super().click()
        if self.on_click is not None:
            self.on_click()


class SwitchDriver(FakeDriver):
    """Fake app that walks home -> drawer -> switcher -> account list."""

    def __init__(self, active="Jerry Atma", account_xml=None):
        self.active = active
        self.account_xml = account_xml or ACCOUNT_LIST_XML
        self.phase = "home"
        self.taps = []
        menu = StepElement(
            content_desc="Menu",
            clickable=True,
            on_click=lambda: self.set_phase("drawer"),
        )
        chevron = StepElement(
            content_desc="Buka pengalih profil, 6 notifikasi",
            clickable=True,
            on_click=lambda: self.set_phase("switcher"),
        )
        close = StepElement(content_desc="Tutup", clickable=True)
        other = StepElement(
            content_desc="Akun lainnyaTitik merah dengan notifikasi baru",
            clickable=True,
            on_click=lambda: self.set_phase("accounts"),
        )
        super().__init__([menu, chevron, other, close])
        self.close_button = close

    def set_phase(self, phase):
        self.phase = phase

    @property
    def page_source(self):
        if self.phase == "accounts":
            return self.account_xml
        if self.phase == "switcher":
            return switcher_xml(self.active)
        return HOME_XML

    @page_source.setter
    def page_source(self, value):
        # FakeDriver.__init__ assigns "" before the phases exist.
        pass

    def execute_script(self, script, args=None):
        super().execute_script(script, args)
        if script == "mobile: clickGesture":
            self.taps.append((args["x"], args["y"]))
            self.switched_name = self._row_at(args["y"])
            self.set_phase("switched")
        return None

    def _row_at(self, y):
        for row in facebook.parse_account_rows(self.account_xml):
            if row["bounds"][1] <= y <= row["bounds"][3]:
                return row["name"]
        return ""

    def find_elements(self, by, value):
        if self.phase == "switched" and by == "-android uiautomator":
            if "Login sebagai" in value:
                return [
                    FakeElement(text=f"Login sebagai {self.switched_name}...")
                ]
        return super().find_elements(by, value)


class SwitchAccountTests(unittest.TestCase):
    URL_PLACEHOLDER = ""

    def test_parse_account_rows_strips_badges_and_skips_buttons(self):
        rows = facebook.parse_account_rows(ACCOUNT_LIST_XML)

        self.assertEqual(
            [row["name"] for row in rows],
            ["Jerry Atma", "Bernard Algozhali", "Mira Angelitha", "Pinehas Asdar"],
        )
        self.assertEqual(rows[1]["bounds"], (53, 1406, 1027, 1585))
        self.assertEqual(rows[1]["desc"], "Bernard Algozhali, 3 notifikasi")

    def test_parse_account_rows_rejects_invalid_xml(self):
        with self.assertRaises(FacebookAutomationError):
            facebook.parse_account_rows("<hierarchy>")

    def test_read_account_reports_profiles_without_switching(self):
        driver = SwitchDriver(active="Jerry Atma")

        result = facebook.read_account(driver, timeout=0.1, delay_range=(0, 0))

        self.assertEqual(result.account, "Jerry Atma")
        self.assertEqual(
            result.accounts,
            ("Jerry Atma", "Bernard Algozhali", "Mira Angelitha", "Pinehas Asdar"),
        )
        self.assertEqual(driver.taps, [])

    def test_switch_account_next_rotates_to_the_least_recently_used(self):
        """The active profile is listed first and last-used is second.

        Taking the row right below the active one would bounce between two
        accounts; "next" must take the last row (longest unused) instead.
        """

        driver = SwitchDriver(active="Jerry Atma")

        result = facebook.switch_account(
            driver, "next", timeout=0.1, delay_range=(0, 0)
        )

        self.assertEqual(result.status, facebook.STATUS_SWITCHED)
        self.assertEqual(result.from_account, "Jerry Atma")
        self.assertEqual(result.to_account, "Pinehas Asdar")
        self.assertTrue(result.switched)
        # Pinehas Asdar row centre: (53+1027)/2, (1764+1943)/2
        self.assertEqual(driver.taps, [(540, 1853)])

    def test_switch_account_next_follows_the_active_row(self):
        """If the active profile is not the first row, take the row after it."""

        driver = SwitchDriver(active="Bernard Algozhali")

        result = facebook.switch_account(
            driver, "next", timeout=0.1, delay_range=(0, 0)
        )

        self.assertEqual(result.status, facebook.STATUS_SWITCHED)
        self.assertEqual(result.from_account, "Bernard Algozhali")
        self.assertEqual(result.to_account, "Mira Angelitha")
        # Mira Angelitha row centre: (53+1027)/2, (1585+1764)/2
        self.assertEqual(driver.taps, [(540, 1674)])

    def test_switch_account_reopens_the_feed_from_a_fullscreen_reel(self):
        """A reel player has no header, so the flow deep links back to the feed."""

        class ReelDriver(SwitchDriver):
            def __init__(self):
                super().__init__()
                self.deep_links = []
                self.set_phase("reel")

            @property
            def page_source(self):
                if self.phase == "reel":
                    return (
                        "<?xml version='1.0' encoding='UTF-8' standalone='yes' ?>"
                        "<hierarchy rotation='0' width='1080' height='2280'>"
                        "<android.widget.Button content-desc='Video' clickable='true'"
                        " bounds='[0,225][1080,2154]' />"
                        "</hierarchy>"
                    )
                return super().page_source

            @page_source.setter
            def page_source(self, value):
                pass

            def execute_script(self, script, args=None):
                args = args or {}
                link = args.get("url") if script == "mobile: deepLink" else (
                    args.get("uri") if script == "mobile: startActivity" else None
                )
                if script == "mobile: startActivity" and str(args.get("component", "")).endswith(".LoginActivity"):
                    link = "fb://feed"  # the launcher restart opens the feed
                if link is not None:
                    self.deep_links.append(link)
                    self.set_phase("home")
                    return None
                return super().execute_script(script, args)

            def find_elements(self, by, value):
                # A full-screen player shows no header controls at all.
                if self.phase == "reel":
                    return []
                return super().find_elements(by, value)

        driver = ReelDriver()

        result = facebook.switch_account(
            driver, "next", timeout=0.1, delay_range=(0, 0)
        )

        self.assertEqual(result.status, facebook.STATUS_SWITCHED)
        self.assertIn("fb://feed", driver.deep_links)

    def test_switch_account_by_name(self):
        driver = SwitchDriver()

        result = facebook.switch_account(
            driver, "mira angelitha", timeout=0.1,
            delay_range=(0, 0),
        )

        self.assertEqual(result.status, facebook.STATUS_SWITCHED)
        self.assertEqual(result.from_account, "Jerry Atma")
        self.assertEqual(result.to_account, "Mira Angelitha")
        # Mira row center: (53+1027)/2, (1585+1764)/2
        self.assertEqual(driver.taps, [(540, 1674)])

    def test_switch_account_reports_an_already_active_profile(self):
        driver = SwitchDriver()

        result = facebook.switch_account(driver, "Jerry Atma", timeout=0.1, delay_range=(0, 0))

        self.assertEqual(result.status, facebook.STATUS_ALREADY_ACTIVE)
        self.assertFalse(result.switched)
        self.assertEqual(driver.taps, [])
        self.assertEqual(driver.close_button.clicked, 1)

    def test_switch_account_lists_available_profiles_when_missing(self):
        driver = SwitchDriver()

        with self.assertRaises(FacebookAutomationError) as ctx:
            facebook.switch_account(driver, "Tidak Ada", timeout=0.1, delay_range=(0, 0))

        self.assertIn("Bernard Algozhali", str(ctx.exception))
        self.assertEqual(driver.taps, [])

    def test_switch_account_rejects_a_non_string_account(self):
        with self.assertRaises(ValueError):
            facebook.switch_account(SwitchDriver(), 42)

    def test_switch_account_defaults_to_next(self):
        driver = SwitchDriver()

        result = facebook.switch_account(driver, timeout=0.1, delay_range=(0, 0))

        self.assertEqual(result.status, facebook.STATUS_SWITCHED)
        self.assertEqual(result.account, "next")

import gi
import json
import re
import threading

gi.require_version("Gtk", "4.0")
gi.require_version("Gtk4LayerShell", "1.0")

from gi.repository import Gtk, Gtk4LayerShell, GLib, Gdk, Pango
import httpx

from config import API_URL, API_KEY, MODEL, SYSTEM_PROMPT, NAMESPACE


CSS = """
window {
    background-color: transparent;
}
#container {
    background-color: rgba(20, 20, 19, 0.96);
    border: 1px solid rgba(217, 119, 87, 0.15);
    border-radius: 12px;
}
#input {
    background: rgba(250, 249, 245, 0.05);
    border: 1px solid rgba(250, 249, 245, 0.08);
    border-radius: 8px;
    color: #faf9f5;
    padding: 10px 14px;
    font-family: "Noto Sans", "Cantarell", sans-serif;
    font-size: 14px;
    font-weight: 500;
    caret-color: #d97757;
}
#input:focus {
    border-color: rgba(217, 119, 87, 0.4);
    background: rgba(250, 249, 245, 0.07);
}
#status {
    color: #b0aea5;
    font-family: "Noto Sans", "Cantarell", sans-serif;
    font-size: 10px;
}
.user-question {
    color: #d97757;
    font-family: "Noto Sans", "Cantarell", sans-serif;
    font-size: 13px;
    font-weight: 500;
    padding: 6px 0px 2px 0px;
}
.ai-response {
    color: #e8e6dc;
    font-family: "Georgia", "Noto Serif", ui-serif, serif;
    font-size: 15px;
    font-weight: 400;
    padding: 4px 0px 8px 0px;
}
.separator {
    background-color: rgba(217, 119, 87, 0.1);
    min-height: 1px;
}
"""


def _escape_pango(text):
    """Escape characters that are special in Pango markup."""
    text = text.replace("&", "&amp;")
    text = text.replace("<", "&lt;")
    text = text.replace(">", "&gt;")
    return text


def _markdown_to_pango(text):
    """Convert basic markdown to Pango markup."""
    text = _escape_pango(text)
    text = re.sub(r'\*\*(.+?)\*\*', r'<b>\1</b>', text)
    text = re.sub(r'(?<!\*)\*([^*]+?)\*(?!\*)', r'<i>\1</i>', text)
    text = re.sub(r'`([^`]+?)`', r'<tt>\1</tt>', text)
    return text


class QuestionOverlay(Gtk.Window):
    def __init__(self, app):
        super().__init__()
        self._app = app
        self._loading = False
        self._current_response_label = None
        self._current_raw_text = ""
        self._chat_history = []  # list of {"role": ..., "content": ...}

        Gtk4LayerShell.init_for_window(self)
        Gtk4LayerShell.set_namespace(self, NAMESPACE)
        Gtk4LayerShell.set_layer(self, Gtk4LayerShell.Layer.OVERLAY)
        Gtk4LayerShell.set_keyboard_mode(
            self, Gtk4LayerShell.KeyboardMode.EXCLUSIVE
        )
        Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.BOTTOM, True)
        Gtk4LayerShell.set_anchor(self, Gtk4LayerShell.Edge.RIGHT, True)
        Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.BOTTOM, 24)
        Gtk4LayerShell.set_margin(self, Gtk4LayerShell.Edge.RIGHT, 24)

        self._build_ui()
        self._apply_css()

        key_ctrl = Gtk.EventControllerKey()
        key_ctrl.connect("key-pressed", self._on_key)
        self.add_controller(key_ctrl)

    def _build_ui(self):
        self.set_default_size(460, -1)

        container = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        container.set_name("container")

        inner = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        inner.set_margin_top(16)
        inner.set_margin_bottom(14)
        inner.set_margin_start(16)
        inner.set_margin_end(16)

        # Input
        self._entry = Gtk.Entry()
        self._entry.set_name("input")
        self._entry.set_placeholder_text("ask anything...")
        self._entry.connect("activate", self._on_submit)
        inner.append(self._entry)

        # Chat history scroll area
        self._response_scroll = Gtk.ScrolledWindow()
        self._response_scroll.set_max_content_height(380)
        self._response_scroll.set_propagate_natural_height(True)
        self._response_scroll.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
        self._response_scroll.set_visible(False)

        self._chat_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        self._chat_box.set_margin_start(2)
        self._chat_box.set_margin_end(2)
        self._response_scroll.set_child(self._chat_box)
        inner.append(self._response_scroll)

        # Status
        self._status = Gtk.Label()
        self._status.set_name("status")
        self._status.set_xalign(1)
        self._status.set_label("esc to close")
        inner.append(self._status)

        container.append(inner)
        self.set_child(container)

    def _apply_css(self):
        provider = Gtk.CssProvider()
        provider.load_from_string(CSS)
        Gtk.StyleContext.add_provider_for_display(
            self.get_display(), provider,
            Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION,
        )

    def _on_key(self, ctrl, keyval, keycode, state):
        if keyval == Gdk.KEY_Escape:
            self._dismiss()
            return True
        return False

    def _on_submit(self, entry):
        question = entry.get_text().strip()
        if not question or self._loading:
            return

        self._loading = True
        self._entry.set_sensitive(False)
        self._entry.set_text("")
        self._response_scroll.set_visible(True)
        self._status.set_label("thinking...")

        # Add separator if not first message
        if len(self._chat_history) > 0:
            sep = Gtk.Separator()
            sep.add_css_class("separator")
            self._chat_box.append(sep)

        # User question
        q_label = Gtk.Label()
        q_label.add_css_class("user-question")
        q_label.set_wrap(True)
        q_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        q_label.set_xalign(0)
        q_label.set_yalign(0)
        q_label.set_markup(f"<b>you</b>  {_escape_pango(question)}")
        self._chat_box.append(q_label)

        # AI response (streams in)
        r_label = Gtk.Label()
        r_label.add_css_class("ai-response")
        r_label.set_wrap(True)
        r_label.set_wrap_mode(Pango.WrapMode.WORD_CHAR)
        r_label.set_xalign(0)
        r_label.set_yalign(0)
        r_label.set_selectable(False)
        self._chat_box.append(r_label)

        self._current_response_label = r_label
        self._current_raw_text = ""

        # Track in chat history
        self._chat_history.append({"role": "user", "content": question})

        thread = threading.Thread(target=self._query_llm, args=(question,), daemon=True)
        thread.start()

    def _query_llm(self, question):
        headers = {"Content-Type": "application/json"}
        if API_KEY:
            headers["Authorization"] = f"Bearer {API_KEY}"

        messages = [{"role": "system", "content": SYSTEM_PROMPT}]
        messages.extend(self._chat_history)

        payload = {
            "model": MODEL,
            "stream": True,
            "keep_alive": -1,
            "reasoning_effort": "none",
            "messages": messages,
        }

        full_text = ""
        try:
            with httpx.stream("POST", API_URL, json=payload, headers=headers, timeout=60) as resp:
                resp.raise_for_status()
                for line in resp.iter_lines():
                    if not line.startswith("data: "):
                        continue
                    data = line[6:]
                    if data == "[DONE]":
                        break
                    chunk = json.loads(data)
                    delta = chunk.get("choices", [{}])[0].get("delta", {})
                    content = delta.get("content", "")
                    if content:
                        full_text += content
                        GLib.idle_add(self._update_response, full_text)

            # Save assistant response to history
            self._chat_history.append({"role": "assistant", "content": full_text})
            GLib.idle_add(self._done)
        except Exception as e:
            GLib.idle_add(self._update_response, f"Error: {e}")
            GLib.idle_add(self._done)

    def _update_response(self, text):
        self._current_raw_text = text
        markup = _markdown_to_pango(text)
        try:
            self._current_response_label.set_markup(markup)
        except GLib.Error:
            self._current_response_label.set_markup(_escape_pango(text))
        # Auto-scroll to bottom
        adj = self._response_scroll.get_vadjustment()
        adj.set_value(adj.get_upper())
        return False

    def _done(self):
        self._loading = False
        self._entry.set_sensitive(True)
        self._entry.grab_focus()
        self._status.set_label("esc to close")
        self._current_response_label = None
        self._current_raw_text = ""
        return False

    def _dismiss(self):
        self.close()
        self._app.quit()


def run_overlay():
    app = Gtk.Application(application_id=f"com.{NAMESPACE}.overlay")

    def on_activate(a):
        win = QuestionOverlay(a)
        a.add_window(win)
        win.present()

    app.connect("activate", on_activate)
    app.run(None)

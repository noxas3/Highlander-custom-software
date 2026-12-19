"""The echo-cancel PipeWire file: well formed and makes its mic the default input."""

from pathlib import Path

CONF = Path(__file__).parent.parent / "deploy" / "pipewire" / "hamish-echo-cancel.conf"


def test_echo_cancel_config_is_well_formed():
    text = "\n".join(line.split("#")[0] for line in CONF.read_text().splitlines())   # drop comments
    assert text.count("{") == text.count("}") and text.count("[") == text.count("]")
    assert "libpipewire-module-echo-cancel" in text and "aec/libspa-aec-webrtc" in text
    assert "monitor.mode = true" in text            # reference = what goes to the speakers
    assert "priority.session = 3000" in text        # becomes the default input for calls

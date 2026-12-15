"""Draw Fjord3D's initial turntable frame in the WebKit runtime bundled with Studio.

Only validated, unindexed float32 triangles arrive on stdin. The original upload,
its filename and its resources are never opened by the browser.
"""
import base64
from pathlib import Path
import sys


def render(pixels, triangles):
    import gi

    gi.require_version("Gtk", "3.0")
    gi.require_version("WebKit2", "4.1")
    from gi.repository import GLib, Gtk, WebKit2

    Gtk.init([])
    manager = WebKit2.UserContentManager()
    manager.register_script_message_handler("frame")
    frame = []

    def ready(_manager, result):
        frame.append(result.get_js_value().to_string())
        Gtk.main_quit()

    manager.connect("script-message-received::frame", ready)
    context = WebKit2.WebContext.new_ephemeral()
    view = WebKit2.WebView(web_context=context, user_content_manager=manager)
    settings = view.get_settings()
    settings.set_enable_webgl(True)
    settings.set_hardware_acceleration_policy(WebKit2.HardwareAccelerationPolicy.ALWAYS)
    view.connect("web-process-terminated", lambda *_: Gtk.main_quit())
    window = Gtk.Window()
    window.add(view)
    window.show_all()

    def encode(data):
        return base64.b64encode(data).decode("ascii")

    static = Path(__file__).parent / "static"
    three = encode((static / "vendor/three/build/three.module.min.js").read_bytes())
    turntable = (static / "model-turntable.js").read_text(encoding="utf-8")
    view.load_html(f"""<!doctype html>
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; script-src 'nonce-frame' data:; connect-src data:">
<script nonce="frame">{turntable}</script>
<script nonce="frame" type="module">
const done = data => window.webkit.messageHandlers.frame.postMessage(data);
try {{
  const T = await import("data:text/javascript;base64,{three}");
  const response = await fetch("data:application/octet-stream;base64,{encode(triangles)}");
  const vertices = new Float32Array(await response.arrayBuffer());
  const geometry = new T.BufferGeometry();
  geometry.setAttribute("position",new T.BufferAttribute(vertices,3));
  geometry.computeVertexNormals();
  const renderer = new T.WebGLRenderer({{antialias:true, alpha:true}});
  window.FjordTurntable.create(T,renderer,new T.Mesh(geometry),{pixels});
  done(renderer.domElement.toDataURL("image/png"));
}} catch (error) {{ done("error: " + error.message.slice(0,120)); }}
</script>""", None)
    GLib.timeout_add_seconds(20, Gtk.main_quit)
    Gtk.main()
    if not frame or not frame[0].startswith("data:image/png;base64,"):
        raise RuntimeError(frame[0][:160] if frame else "First frame timed out")
    return base64.b64decode(frame[0].split(",", 1)[1], validate=True)


if __name__ == "__main__":
    size = int(sys.argv[1])
    limit = 200_000 * 3 * 3 * 4
    data = sys.stdin.buffer.read(limit + 1)
    if not 96 <= size <= 2048 or not 0 < len(data) <= limit or len(data) % 36:
        raise ValueError("Invalid thumbnail request")
    sys.stdout.buffer.write(render(size, data))

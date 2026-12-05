"""Use the pointer position so wheel input reaches nested scroll containers too."""


def scroll_page(page, action):
    viewport = page.viewport_size or {"width": 1440, "height": 900}
    x = max(0, min(viewport["width"] - 1, float(action.get("x", viewport["width"] / 2))))
    y = max(0, min(viewport["height"] - 1, float(action.get("y", viewport["height"] / 2))))
    page.mouse.move(x, y)
    page.mouse.wheel(float(action.get("delta_x", 0)), float(action.get("delta_y", 0)))
    # Wheel dispatch returns before Chromium paints the resulting scroll position.
    page.wait_for_timeout(100)

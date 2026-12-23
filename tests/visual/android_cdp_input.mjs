// Dispatch a complete mouse click on the same DevTools connection.
export async function clickAt(command, {x, y}) {
  if (!Number.isFinite(x) || !Number.isFinite(y) || x < 0 || y < 0) {
    throw new Error("Invalid input point");
  }
  const point = {x, y, button: "left", clickCount: 1};
  await command("Input.dispatchMouseEvent", {...point, type: "mousePressed", buttons: 1});
  return command("Input.dispatchMouseEvent", {...point, type: "mouseReleased", buttons: 0});
}

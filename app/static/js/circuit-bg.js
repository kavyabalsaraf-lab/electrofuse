/* Subtle animated circuit-board background for the Electrofuse hero */
document.addEventListener("DOMContentLoaded", () => {
  const canvas = document.getElementById("circuitCanvas");
  if (!canvas || !canvas.getContext) return;
  if (window.matchMedia("(prefers-reduced-motion: reduce)").matches) return;

  const ctx = canvas.getContext("2d");
  let width = 0;
  let height = 0;
  const grid = 48;
  let traces = [];

  function buildTraces() {
    traces = [];
    const cols = Math.ceil(width / grid);
    const rows = Math.ceil(height / grid);
    const count = Math.min(26, Math.max(12, Math.floor((cols * rows) / 14)));
    for (let i = 0; i < count; i++) {
      let x = Math.floor(Math.random() * cols) * grid;
      let y = Math.floor(Math.random() * rows) * grid;
      const points = [{ x, y }];
      const segs = 3 + Math.floor(Math.random() * 4);
      for (let s = 0; s < segs; s++) {
        const horiz = s % 2 === 0;
        const step = (Math.random() > 0.5 ? 1 : -1) * (1 + Math.floor(Math.random() * 3)) * grid;
        if (horiz) x += step;
        else y += step;
        points.push({ x, y });
      }
      traces.push({
        points,
        progress: Math.random(),
        speed: 0.0018 + Math.random() * 0.0022,
        purple: Math.random() > 0.55,
      });
    }
  }

  function resize() {
    const rect = canvas.parentElement.getBoundingClientRect();
    width = canvas.width = Math.max(1, Math.floor(rect.width));
    height = canvas.height = Math.max(1, Math.floor(rect.height));
    buildTraces();
  }

  function draw() {
    ctx.clearRect(0, 0, width, height);

    for (const trace of traces) {
      const pts = trace.points;
      ctx.beginPath();
      ctx.moveTo(pts[0].x, pts[0].y);
      for (let i = 1; i < pts.length; i++) {
        ctx.lineTo(pts[i].x, pts[i].y);
      }
      ctx.strokeStyle = trace.purple
        ? "rgba(139, 92, 246, 0.22)"
        : "rgba(22, 139, 255, 0.22)";
      ctx.lineWidth = 1.25;
      ctx.stroke();

      // Endpoint pads
      const start = pts[0];
      const end = pts[pts.length - 1];
      ctx.fillStyle = trace.purple ? "rgba(139, 92, 246, 0.45)" : "rgba(22, 139, 255, 0.45)";
      ctx.beginPath();
      ctx.arc(start.x, start.y, 2.5, 0, Math.PI * 2);
      ctx.arc(end.x, end.y, 2.5, 0, Math.PI * 2);
      ctx.fill();

      // Moving signal pulse
      trace.progress = (trace.progress + trace.speed) % 1;
      const segCount = pts.length - 1;
      const scaled = trace.progress * segCount;
      const idx = Math.min(segCount - 1, Math.floor(scaled));
      const localT = scaled - idx;
      const px = pts[idx].x + (pts[idx + 1].x - pts[idx].x) * localT;
      const py = pts[idx].y + (pts[idx + 1].y - pts[idx].y) * localT;

      ctx.beginPath();
      ctx.arc(px, py, 3, 0, Math.PI * 2);
      ctx.fillStyle = trace.purple ? "#A78BFA" : "#60A5FA";
      ctx.shadowColor = trace.purple ? "#8B5CF6" : "#168BFF";
      ctx.shadowBlur = 10;
      ctx.fill();
      ctx.shadowBlur = 0;
    }

    window.requestAnimationFrame(draw);
  }

  resize();
  window.addEventListener("resize", resize);
  draw();
});


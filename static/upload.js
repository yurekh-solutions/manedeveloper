/* Mane Developers · file-upload cards
   Turns every .dz element into a drag & drop zone with live previews.
   No dependencies — runs on the pages that carry a file input. */
(function () {
  "use strict";

  function human(bytes) {
    if (bytes >= 1048576) return (bytes / 1048576).toFixed(1) + " MB";
    if (bytes >= 1024) return Math.round(bytes / 1024) + " KB";
    return bytes + " B";
  }

  function describe(zone, input) {
    const files = Array.from(input.files || []);
    const out = zone.querySelector(".dz-file");
    const clear = zone.querySelector(".dz-rm");
    let prev = zone.querySelector(".dzPrev");

    if (!files.length) {
      zone.classList.remove("has-file");
      if (out) out.textContent = "";
      if (clear) clear.classList.add("hidden");
      if (prev) prev.innerHTML = "";
      return;
    }

    zone.classList.add("has-file");
    const total = files.reduce((n, f) => n + f.size, 0);
    const label = files.length === 1
      ? files[0].name + " · " + human(files[0].size)
      : files.length + " files · " + human(total);
    if (out) out.textContent = label;
    if (clear) clear.classList.remove("hidden");

    /* thumbnails for image picks (video/sheet just get the name line) */
    const wantsPrev = (input.accept || "").indexOf("image") === 0;
    if (!wantsPrev) { if (prev) prev.innerHTML = ""; return; }
    if (!prev) {
      prev = document.createElement("div");
      prev.className = "dzPrev";
      zone.appendChild(prev);
    }
    prev.innerHTML = "";
    files.slice(0, 10).forEach(function (f) {
      if (!/^image\//.test(f.type)) return;
      const img = document.createElement("img");
      img.alt = "";
      img.src = URL.createObjectURL(f);
      prev.appendChild(img);
    });
  }

  /* keep a FileList across drops so multiple drops pile up instead of replacing */
  function store(input) {
    if (!input.dataset.acc) input._acc = [];
    input._acc = Array.from(input.files || []);
  }

  function wire(zone) {
    const input = zone.querySelector('input[type=file]');
    if (!input) return;

    input.addEventListener("change", function () { store(input); describe(zone, input); });

    const clear = zone.querySelector(".dz-rm");
    if (clear) {
      clear.addEventListener("click", function (e) {
        e.preventDefault();
        e.stopPropagation();
        input.value = "";
        input._acc = [];
        describe(zone, input);
      });
    }

    ["dragenter", "dragover"].forEach(function (ev) {
      zone.addEventListener(ev, function (e) {
        e.preventDefault();
        zone.classList.add("is-drag");
      });
    });
    ["dragleave", "dragend"].forEach(function (ev) {
      zone.addEventListener(ev, function () { zone.classList.remove("is-drag"); });
    });

    zone.addEventListener("drop", function (e) {
      e.preventDefault();
      zone.classList.remove("is-drag");
      const dropped = Array.from((e.dataTransfer && e.dataTransfer.files) || []);
      if (!dropped.length) return;
      const list = new DataTransfer();
      const keep = input._acc || [];
      keep.concat(dropped).forEach(function (f) {
        const okType = !input.accept || matches(input.accept, f);
        if (okType) list.items.add(f);
      });
      input.files = list.files;
      store(input);
      describe(zone, input);
    });
  }

  function matches(accept, file) {
    return accept.split(",").some(function (rule) {
      rule = rule.trim().toLowerCase();
      if (!rule) return false;
      if (rule.charAt(0) === ".") return file.name.toLowerCase().endsWith(rule);
      if (rule.slice(-2) === "/*") return file.type.startsWith(rule.slice(0, -1));
      return file.type === rule;
    });
  }

  /* already-uploaded media: tap a tile to mark it for removal */
  function wireTiles() {
    document.querySelectorAll(".mediaTile input[type=checkbox]").forEach(function (box) {
      const tile = box.closest(".mediaTile");
      if (!tile) return;
      box.addEventListener("change", function () {
        tile.classList.toggle("is-off", box.checked);
      });
    });
  }

  document.addEventListener("DOMContentLoaded", function () {
    document.querySelectorAll(".dz").forEach(wire);
    wireTiles();
  });
})();

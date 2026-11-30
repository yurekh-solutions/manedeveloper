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

  /* Photos are shrunk in the browser before they go anywhere: long edge 1600px,
     JPEG quality stepped down until the file is under 1 MB. Ten photos then cost
     about 5 MB instead of 60, so saving and the buyer's page stay quick. */
  var PHOTO_LIMIT = 1000 * 1000;
  var LONG_EDGE = 1600;

  function redraw(file, edge, quality) {
    return new Promise(function (resolve) {
      var url = URL.createObjectURL(file);
      var img = new Image();
      img.onload = function () {
        URL.revokeObjectURL(url);
        var scale = Math.min(1, edge / Math.max(img.naturalWidth, img.naturalHeight));
        var cv = document.createElement("canvas");
        cv.width = Math.max(1, Math.round(img.naturalWidth * scale));
        cv.height = Math.max(1, Math.round(img.naturalHeight * scale));
        var ctx = cv.getContext("2d");
        ctx.fillStyle = "#fff";          /* a transparent PNG gets white, not black */
        ctx.fillRect(0, 0, cv.width, cv.height);
        ctx.drawImage(img, 0, 0, cv.width, cv.height);
        cv.toBlob(function (blob) { resolve(blob); }, "image/jpeg", quality);
      };
      img.onerror = function () { URL.revokeObjectURL(url); resolve(null); };
      img.src = url;
    });
  }

  function squeeze(file) {
    var type = file.type || "";
    if (type.indexOf("image/") !== 0) return Promise.resolve(null);
    if (/gif|svg|heic/i.test(type)) return Promise.resolve(null);
    if (file.size <= PHOTO_LIMIT * 0.92) return Promise.resolve(null);
    var edge = LONG_EDGE, quality = 0.84;
    function attempt(step, blob) {
      if (step >= 9) {
        if (!blob || blob.size >= file.size) return null;
        return new File([blob], file.name.replace(/\.[^.]+$/, "") + ".jpg",
                        { type: "image/jpeg", lastModified: Date.now() });
      }
      if (blob && blob.size <= PHOTO_LIMIT) {
        if (blob.size >= file.size) return null;
        return new File([blob], file.name.replace(/\.[^.]+$/, "") + ".jpg",
                        { type: "image/jpeg", lastModified: Date.now() });
      }
      return redraw(file, edge, quality).then(function (next) {
        if (!next) return null;
        if (next.size > PHOTO_LIMIT) {
          if (quality > 0.6) quality -= 0.07;
          else { edge = Math.round(edge * 0.8); quality = 0.78; }
        }
        return attempt(step + 1, next);
      });
    }
    return attempt(0, null);
  }

  async function squeezeAll(input) {
    var files = Array.from(input.files || []);
    if (!files.length || typeof DataTransfer === "undefined") return;
    var zone = input.closest(".dz");
    var note = zone && zone.querySelector(".dz-file");
    if (note) note.textContent = "Shrinking " + files.length + (files.length > 1 ? " photos…" : " photo…");
    var list = new DataTransfer();
    for (var i = 0; i < files.length; i++) {
      var small = await squeeze(files[i]);
      list.items.add(small || files[i]);
    }
    input.files = list.files;
    input._acc = Array.from(list.files);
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
      if (prev) { prev.innerHTML = ""; prev.classList.add("hidden"); }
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
    prev.classList.remove("hidden");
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
    const maxMb = parseInt(input.dataset.maxMb || "0", 10);

    /* a video over the ceiling would be refused by the server, so say it here */
    function checkSize() {
      input.setCustomValidity("");
      if (!maxMb) return;
      const big = Array.from(input.files || []).find(function (f) { return f.size > maxMb * 1048576; });
      if (big) {
        input.setCustomValidity("That video is " + human(big.size) + " — the limit is " +
                                maxMb + " MB. Paste a video link instead.");
      }
    }

    input.addEventListener("change", async function () {
      if (input.name === "photos") await squeezeAll(input);
      checkSize();
      store(input);
      describe(zone, input);
    });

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
      if (input.name === "photos") {
        squeezeAll(input).then(function () { checkSize(); store(input); describe(zone, input); });
        return;
      }
      checkSize();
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

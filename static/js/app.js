(function () {
  // Photo preview
  var photo = document.getElementById('photo');
  var preview = document.getElementById('preview');
  if (photo && preview) {
    photo.addEventListener('change', function () {
      var f = photo.files && photo.files[0];
      if (!f) { preview.hidden = true; return; }
      preview.src = URL.createObjectURL(f);
      preview.hidden = false;
    });
  }

  // "Use my location" - fills hidden lat/lng, tries to prefill the address
  var geoBtn = document.getElementById('geoBtn');
  if (geoBtn) {
    var status = document.getElementById('geoStatus');
    geoBtn.addEventListener('click', function () {
      if (!navigator.geolocation) { status.textContent = 'Location is not supported on this device.'; return; }
      status.textContent = 'Getting location…';
      navigator.geolocation.getCurrentPosition(function (pos) {
        var lat = pos.coords.latitude, lng = pos.coords.longitude;
        document.getElementById('lat').value = lat.toFixed(6);
        document.getElementById('lng').value = lng.toFixed(6);
        status.textContent = '✔ Location captured (' + lat.toFixed(4) + ', ' + lng.toFixed(4) + ')';
        var addr = document.getElementById('address');
        if (addr && !addr.value) {
          fetch('https://nominatim.openstreetmap.org/reverse?format=jsonv2&lat=' + lat + '&lon=' + lng)
            .then(function (r) { return r.json(); })
            .then(function (d) { if (d && d.display_name && !addr.value) addr.value = d.display_name; })
            .catch(function () { /* address stays manual */ });
        }
      }, function () {
        status.textContent = 'Could not get location. Please type the address instead.';
      }, { enableHighAccuracy: true, timeout: 12000 });
    });
  }

  // Copy ticket button
  document.querySelectorAll('[data-copy]').forEach(function (b) {
    b.addEventListener('click', function () {
      var t = b.getAttribute('data-copy');
      (navigator.clipboard ? navigator.clipboard.writeText(t) : Promise.reject())
        .then(function () { b.textContent = 'Copied ✔'; })
        .catch(function () { b.textContent = t; });
    });
  });

  // Admin assign: show only officers of the chosen department
  var deptSel = document.getElementById('deptSel');
  var offSel = document.getElementById('officerSel');
  if (deptSel && offSel) {
    var sync = function () {
      Array.prototype.forEach.call(offSel.options, function (o) {
        var d = o.getAttribute('data-dept');
        o.hidden = !!d && d !== deptSel.value;
        if (o.hidden && o.selected) offSel.value = '';
      });
    };
    deptSel.addEventListener('change', sync);
    sync();
  }
})();

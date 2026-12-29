/* The search box and the list of versions. The page works without it. */
(function () {
  'use strict';
  var root = document.documentElement.dataset.root || '';
  var box = document.getElementById('q'), list = document.getElementById('found'), parts = null, asked = 0;

  function words(text) {
    return Array.from(new Set((text.toLowerCase().match(/[\p{L}\p{N}_.-]+/gu) || []).slice(0, 12)
      .map(function (word) { return word.replace(/^[.-]+|[.-]+$/g, ''); }).filter(Boolean)));
  }

  /* The same rule as help_index.search in the program. */
  function search(query, limit) {
    var want = words(query);
    var rows = want.length ? parts.map(function (part, order) {
      var page = part.page.toLowerCase(), title = part.title.toLowerCase(), text = part.text.toLowerCase(), have = 0, sum = part.manual ? 5 : 0;
      want.forEach(function (word) {
        var hit = (title.indexOf(word) >= 0 ? 6 : 0) + (page.indexOf(word) >= 0 ? 3 : 0) + Math.min(4, text.split(word).length - 1);
        have += hit > 0 ? 1 : 0;
        sum += hit;
      });
      return { have: have, sum: sum, order: order, part: part };
    }) : [];
    var most = rows.reduce(function (top, row) { return Math.max(top, row.have); }, 0);
    return rows.filter(function (row) { return most > 0 && row.have === most && (most === want.length || most * 2 >= want.length); })
      .sort(function (a, b) { return b.sum - a.sum || a.order - b.order; }).slice(0, limit)
      .map(function (row) { return { part: row.part, snippet: around(row.part.text, want) }; });
  }

  function around(text, want) {
    var low = text.toLowerCase(), at = want.reduce(function (first, word) {
      var spot = low.indexOf(word);
      return spot >= 0 && (first < 0 || spot < first) ? spot : first;
    }, -1);
    var start = at > 60 ? text.lastIndexOf(' ', at - 60) + 1 : 0;
    return (start ? '… ' : '') + text.slice(start, start + 180) + (start + 180 < text.length ? ' …' : '');
  }

  function show(rows, said) {
    list.textContent = '';
    rows.forEach(function (row) {
      var item = document.createElement('li'), link = document.createElement('a'), note = document.createElement('small');
      link.href = root + row.part.slug + '/' + (row.part.anchor ? '#' + encodeURIComponent(row.part.anchor) : '');
      link.textContent = row.part.title === row.part.page ? row.part.page : row.part.page + ' › ' + row.part.title;
      note.textContent = row.snippet;
      item.append(link, note);
      list.append(item);
    });
    if (said) {
      var none = document.createElement('li');
      none.textContent = said;
      list.append(none);
    }
  }

  function find() {
    var query = box.value, turn = ++asked;
    if (!query.trim()) { show([]); return; }
    (parts ? Promise.resolve() : fetch(root + 'search.json').then(function (answer) { return answer.json(); }).then(function (data) { parts = data.parts; }))
      .then(function () {
        if (turn !== asked) return;
        var rows = search(query, 12);
        show(rows, rows.length ? '' : 'Nothing in this documentation has these words.');
      }, function () { show([], 'The search index could not be loaded.'); });
  }

  if (box && list) {
    box.closest('form').addEventListener('submit', function (event) { event.preventDefault(); find(); });
    box.addEventListener('input', find);
    document.addEventListener('keydown', function (event) { if (event.key === 'Escape') { show([]); } });
    var given = new URLSearchParams(location.search).get('q');
    if (given) { box.value = given; find(); }
  }

  var chooser = document.getElementById('versions');
  if (chooser) {
    fetch(root + '../versions.json').then(function (answer) { return answer.json(); }).then(function (data) {
      if (data.versions.length < 2) return;
      var here = document.documentElement.dataset.version, select = document.createElement('select');
      select.setAttribute('aria-label', 'Version');
      data.versions.forEach(function (version) {
        var option = new Option(version, version);
        option.selected = version === here;
        select.append(option);
      });
      select.addEventListener('change', function () { location.href = root + '../' + select.value + '/' + (document.documentElement.dataset.slug || ''); });
      chooser.replaceChildren(select);
    }).catch(function () { /* one version, opened from a disk: the text stays */ });
  }
}());

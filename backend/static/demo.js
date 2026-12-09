(() => {
  const search = document.getElementById("search");
  const state = document.getElementById("state");
  const rows = [...document.querySelectorAll("#instances tr")];
  const apply = () => {
    const query = search.value.trim().toLowerCase();
    let visible = 0;
    rows.forEach(row => {
      const matchesText = row.textContent.toLowerCase().includes(query);
      const matchesState = !state.value || row.dataset.state === state.value;
      row.hidden = !(matchesText && matchesState);
      if (!row.hidden) visible++;
    });
    document.getElementById("result-count").textContent =
      `Showing ${visible} of 12 illustrative instances (6 sample rows available in this preview).`;
  };
  search.addEventListener("input", apply);
  state.addEventListener("change", apply);
})();

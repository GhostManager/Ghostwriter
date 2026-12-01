document.querySelectorAll("[data-token-filter]").forEach((filters) => {
    const search = filters.querySelector('input[type="search"]');
    const projectStatus = filters.querySelector("select");
    const reset = filters.querySelector("button");
    const defaultProjectStatus = projectStatus?.querySelector("option[selected]")?.value;
    const status = filters.querySelector('[role="status"]');
    const hint = filters.querySelector("[data-filter-hint]");
    const defaultHint = hint.textContent;
    const select = document.getElementById(search.getAttribute("aria-controls"));
    const options = Array.from(select.options, (option) => ({
        option,
        text: option.label.toLowerCase(),
    }));
    const resource = filters.dataset.tokenFilter;
    const hasOptions = options.some(({ option }) => option.value);
    let matchCount = 0;
    let soleMatch = null;
    let automaticSelection = null;
    let retainedOptions = [];

    function updateStatus() {
        const hasSearch = Boolean(search.value.trim());
        const isFiltered = hasSearch || projectStatus?.value !== defaultProjectStatus;
        const countLabel = matchCount === 1 ? "match" : "matches";
        const message = matchCount
            ? `${matchCount} ${isFiltered ? countLabel : "available"}`
            : (hasOptions ? "No matches" : `No ${resource} available`);
        if (status.textContent !== message) {
            status.textContent = message;
        }

        let instruction = defaultHint;
        if (hasSearch && soleMatch && !soleMatch.selected) {
            instruction = "Press Enter to select the match.";
        } else if (retainedOptions.length) {
            instruction = "Selections outside the filters stay visible.";
        } else if (hasSearch && soleMatch?.selected) {
            instruction = "Only match selected.";
        }
        if (hint.textContent !== instruction) {
            hint.textContent = instruction;
        }
    }

    function applyFilters() {
        const query = search.value.toLowerCase().trim();
        const terms = query.split(/\s+/);
        const completion = projectStatus?.value;
        const selected = new Set(Array.from(select.selectedOptions).filter((option) =>
            option.value && option !== automaticSelection
        ));
        const visibleOptions = document.createDocumentFragment();
        matchCount = 0;
        soleMatch = null;
        retainedOptions = [];

        for (const { option, text } of options) {
            if (!option.value) {
                visibleOptions.append(option);
                continue;
            }
            const matches = (!completion || option.dataset.projectStatus === completion)
                && terms.every((term) => text.includes(term));
            if (matches) {
                matchCount += 1;
                soleMatch = option;
            } else if (selected.has(option)) {
                retainedOptions.push(option);
            } else {
                continue;
            }
            visibleOptions.append(option);
        }

        if (matchCount !== 1) soleMatch = null;
        // Follow the search only while the user has not chosen an oplog explicitly.
        automaticSelection = query && !select.multiple && !selected.size ? soleMatch : null;

        // Keep the original Django field and restore selections after moving its options.
        select.replaceChildren(visibleOptions);
        if (select.multiple) {
            for (const option of select.options) {
                option.selected = selected.has(option);
            }
        } else {
            select.value = (selected.values().next().value ?? automaticSelection)?.value ?? "";
        }
        reset.disabled = !search.value && completion === defaultProjectStatus;
        updateStatus();
    }

    search.addEventListener("input", applyFilters);
    search.addEventListener("keydown", (event) => {
        if (event.key !== "Enter" || event.isComposing) return;

        event.preventDefault();
        if (soleMatch && search.value.trim()) {
            soleMatch.selected = true;
            $(select).trigger("change");
        }
    });
    projectStatus?.addEventListener("change", applyFilters);
    reset.addEventListener("click", () => {
        search.value = "";
        if (projectStatus) {
            projectStatus.value = defaultProjectStatus;
        }
        search.focus();
        applyFilters();
    });
    $(select).on("change", () => {
        automaticSelection = null;
        retainedOptions = retainedOptions.filter((option) => {
            if (option.selected) return true;
            option.remove();
            return false;
        });
        updateStatus();
    });

    select.labels[0]?.after(status);
    applyFilters();
    filters.hidden = false;
});

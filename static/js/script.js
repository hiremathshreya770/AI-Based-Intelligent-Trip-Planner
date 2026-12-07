console.log("JavaScript loaded successfully for AI-Based Intelligent Trip Planner.");

document.addEventListener("DOMContentLoaded", () => {
    const menuToggle = document.getElementById("menu-toggle");
    const navMenu = document.getElementById("nav-menu");
    const navLinks = document.querySelectorAll(".nav-link");
    const registerForm = document.getElementById("register-form");
    const clientError = document.getElementById("client-error");
    const createTripForm = document.getElementById("create-trip-form");
    const tripClientError = document.getElementById("trip-client-error");
    const loadingOverlay = document.getElementById("loading-overlay");
    const loadingText = document.getElementById("loading-text");

    function showLoading(message) {
        if (!loadingOverlay || !loadingText) return;
        loadingText.textContent = message || "Loading...";
        loadingOverlay.hidden = false;
    }

    // Ensure loading overlay resets if user returns via browser Back/Forward cache
    window.addEventListener("pageshow", () => {
        if (loadingOverlay) {
            loadingOverlay.hidden = true;
        }
    });

    // Toggle mobile navigation menu
    if (menuToggle && navMenu) {
        menuToggle.addEventListener("click", () => {
            const isOpen = navMenu.classList.toggle("active");
            menuToggle.setAttribute("aria-expanded", String(isOpen));
        });
    }

    // Close mobile menu when a navigation link is clicked
    navLinks.forEach((link) => {
        link.addEventListener("click", () => {
            if (navMenu && navMenu.classList.contains("active")) {
                navMenu.classList.remove("active");
                if (menuToggle) {
                    menuToggle.setAttribute("aria-expanded", "false");
                }
            }
        });
    });

    // Client-side helper validation on the registration form
    if (registerForm && clientError) {
        registerForm.addEventListener("submit", (event) => {
            const name = document.getElementById("name").value.trim();
            const email = document.getElementById("email").value.trim();
            const password = document.getElementById("password").value;
            const confirmPassword = document.getElementById("confirm_password").value;

            let message = "";
            if (!name || !email || !password || !confirmPassword) {
                message = "All fields are required.";
            } else if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(email)) {
                message = "Please enter a valid email address.";
            } else if (password !== confirmPassword) {
                message = "Password and confirm password do not match.";
            }

            if (message) {
                event.preventDefault();
                clientError.textContent = message;
                clientError.hidden = false;
            } else {
                clientError.hidden = true;
            }
        });
    }

    // Client-side validation & India place autocomplete (From & To) on Create/Edit Trip form
    if (createTripForm && tripClientError) {
        const originInput = document.getElementById("origin");
        const originSuggestionsBox = document.getElementById("origin-suggestions");
        const destinationInput = document.getElementById("destination");
        const destinationSuggestionsBox = document.getElementById("destination-suggestions");
        const startDateInput = document.getElementById("start_date");
        const endDateInput = document.getElementById("end_date");
        const today = new Date();
        const todayStr = [
            today.getFullYear(),
            String(today.getMonth() + 1).padStart(2, "0"),
            String(today.getDate()).padStart(2, "0"),
        ].join("-");

        function setupPlaceAutocomplete(inputEl, boxEl) {
            if (!inputEl || !boxEl) return;
            let searchTimer = null;

            function hideSuggestions() {
                boxEl.hidden = true;
                boxEl.innerHTML = "";
            }

            async function loadPlaceMatches(query) {
                if (!query.trim()) {
                    hideSuggestions();
                    return;
                }
                try {
                    const resp = await fetch(`/api/places?q=${encodeURIComponent(query)}`);
                    if (!resp.ok) {
                        hideSuggestions();
                        return;
                    }
                    const items = await resp.json();
                    if (!Array.isArray(items) || items.length === 0) {
                        hideSuggestions();
                        return;
                    }
                    boxEl.innerHTML = "";
                    items.forEach((item) => {
                        const optionBtn = document.createElement("button");
                        optionBtn.type = "button";
                        optionBtn.className = "autocomplete-item";
                        optionBtn.setAttribute("role", "option");

                        const nameSpan = document.createElement("span");
                        nameSpan.className = "ac-name";
                        nameSpan.textContent = item.display_name;

                        const metaSpan = document.createElement("span");
                        metaSpan.className = "ac-meta";
                        metaSpan.textContent = item.place_type || item.tourism_category || "";

                        optionBtn.appendChild(nameSpan);
                        optionBtn.appendChild(metaSpan);

                        optionBtn.addEventListener("click", () => {
                            inputEl.value = item.display_name;
                            hideSuggestions();
                        });
                        boxEl.appendChild(optionBtn);
                    });
                    boxEl.hidden = false;
                } catch (_err) {
                    hideSuggestions();
                }
            }

            inputEl.addEventListener("input", () => {
                clearTimeout(searchTimer);
                searchTimer = setTimeout(() => {
                    loadPlaceMatches(inputEl.value);
                }, 180);
            });

            document.addEventListener("click", (event) => {
                if (!boxEl.contains(event.target) && event.target !== inputEl) {
                    hideSuggestions();
                }
            });
        }

        setupPlaceAutocomplete(originInput, originSuggestionsBox);
        setupPlaceAutocomplete(destinationInput, destinationSuggestionsBox);

        const transportSelect = document.getElementById("transport");
        const fuelInputsRow = document.getElementById("fuel-inputs-row");
        const mileageInput = document.getElementById("vehicle_mileage");
        const fuelPriceInput = document.getElementById("fuel_price");
        const carDefMileage = createTripForm.dataset.defaultCarMileage || "15";
        const bikeDefMileage = createTripForm.dataset.defaultBikeMileage || "45";
        const defFuelPrice = createTripForm.dataset.defaultFuelPrice || "102";

        function syncFuelInputsVisibility() {
            if (!transportSelect || !fuelInputsRow) return;
            const mode = transportSelect.value;
            const isFuel = mode === "Car" || mode === "Bike / Two Wheeler" || mode === "Two Wheeler" || mode === "Bike";
            fuelInputsRow.hidden = !isFuel;
            if (isFuel && mileageInput) {
                const cur = mileageInput.value.trim();
                if (!cur || cur === carDefMileage || cur === bikeDefMileage) {
                    mileageInput.value = mode === "Car" ? carDefMileage : bikeDefMileage;
                }
            }
            if (isFuel && fuelPriceInput && !fuelPriceInput.value.trim()) {
                fuelPriceInput.value = defFuelPrice;
            }
        }

        if (transportSelect && fuelInputsRow) {
            syncFuelInputsVisibility();
            transportSelect.addEventListener("change", syncFuelInputsVisibility);
        }

        if (startDateInput && !startDateInput.min) {
            startDateInput.min = todayStr;
        }

        // Keep end date min attribute synced with selected start date
        if (startDateInput && endDateInput) {
            startDateInput.addEventListener("change", () => {
                if (startDateInput.value) {
                    endDateInput.min = startDateInput.value;
                } else {
                    endDateInput.removeAttribute("min");
                }
            });
        }

        createTripForm.addEventListener("submit", (event) => {
            const origin = originInput ? originInput.value.trim() : "";
            const destination = destinationInput ? destinationInput.value.trim() : "";
            const startDate = startDateInput ? startDateInput.value : "";
            const endDate = endDateInput ? endDateInput.value : "";
            const travellers = Number(document.getElementById("travellers").value);
            const budget = Number(document.getElementById("budget").value);
            const selectedInterests = createTripForm.querySelectorAll('input[name="interests"]:checked');
            const accommodation = document.getElementById("accommodation").value;
            const transport = document.getElementById("transport").value;

            let message = "";
            if (!origin || !destination || !startDate || !endDate || !document.getElementById("travellers").value || !document.getElementById("budget").value) {
                message = "Please fill in all required trip fields including From and To locations.";
            } else if (origin.toLowerCase() === destination.toLowerCase()) {
                message = "Origin and destination cannot be the same location.";
            } else if (startDate < todayStr) {
                message = "Start date cannot be in the past.";
            } else if (endDate < startDate) {
                message = "End date cannot be before start date.";
            } else if (!Number.isInteger(travellers) || travellers < 1 || travellers > 100) {
                message = "Number of travellers must be between 1 and 100.";
            } else if (Number.isNaN(budget) || budget < 1) {
                message = "Total budget must be at least ₹1.";
            } else if (selectedInterests.length === 0) {
                message = "Please select at least one interest.";
            } else if (!accommodation) {
                message = "Please select an accommodation preference.";
            } else if (!transport) {
                message = "Please select a transport preference.";
            }

            if (message) {
                event.preventDefault();
                tripClientError.textContent = message;
                tripClientError.hidden = false;
                tripClientError.scrollIntoView({ behavior: "smooth", block: "nearest" });
            } else {
                tripClientError.hidden = true;
                showLoading(createTripForm.dataset.loadingMessage || "Processing...");
            }
        });
    }

    // Sync Start / End dates on interactive Weather Forecast lookup form
    const wxStart = document.getElementById("wx-start-date");
    const wxEnd = document.getElementById("wx-end-date");
    if (wxStart && wxEnd) {
        if (wxStart.value) {
            wxEnd.min = wxStart.value;
        }
        wxStart.addEventListener("change", () => {
            if (wxStart.value) {
                wxEnd.min = wxStart.value;
            } else {
                wxEnd.removeAttribute("min");
            }
        });
    }

    // Loading state for other forms that declare data-loading-message
    document.querySelectorAll("form[data-loading-message]").forEach((form) => {
        if (form.id === "create-trip-form") return;
        form.addEventListener("submit", () => {
            showLoading(form.dataset.loadingMessage);
        });
    });

    // Loading state for action links that declare data-loading-message
    document.querySelectorAll("a[data-loading-message]").forEach((link) => {
        link.addEventListener("click", () => {
            showLoading(link.dataset.loadingMessage);
        });
    });

    // Confirmation prompt before deleting a saved trip
    document.querySelectorAll(".delete-trip-form").forEach((form) => {
        form.addEventListener("submit", (event) => {
            const confirmed = window.confirm(
                "Are you sure you want to delete this saved trip? This action cannot be undone."
            );
            if (!confirmed) {
                event.preventDefault();
            } else {
                showLoading("Deleting saved trip...");
            }
        });
    });

    // ========================================================
    // Tabbed Trip Results Switcher (#results-tabs)
    // ========================================================
    const resultsTabsNav = document.getElementById("results-tabs");
    const tabButtons = resultsTabsNav ? Array.from(resultsTabsNav.querySelectorAll(".tab-btn[data-tab]")) : [];
    const tabPanels = Array.from(document.querySelectorAll(".tab-panel"));
    let routeMapObj = null;
    let routeCorridorBounds = null;

    function activateResultTab(targetId, shouldScroll = false) {
        if (!targetId || tabButtons.length === 0 || tabPanels.length === 0) return;
        const targetPanel = document.getElementById(targetId);
        if (!targetPanel) return;

        tabButtons.forEach((btn) => {
            const isMatch = btn.dataset.tab === targetId;
            btn.classList.toggle("active", isMatch);
            btn.setAttribute("aria-selected", isMatch ? "true" : "false");
        });

        tabPanels.forEach((panel) => {
            const isMatch = panel.id === targetId;
            panel.hidden = !isMatch;
            panel.classList.toggle("active", isMatch);
        });

        if (targetId === "tab-route" && routeMapObj) {
            window.setTimeout(() => {
                routeMapObj.invalidateSize();
                if (routeCorridorBounds && routeCorridorBounds.isValid()) {
                    routeMapObj.fitBounds(routeCorridorBounds, { padding: [28, 28], maxZoom: 12 });
                }
            }, 80);
        }

        if (shouldScroll && resultsTabsNav) {
            resultsTabsNav.scrollIntoView({ behavior: "smooth", block: "start" });
        }
    }

    if (tabButtons.length > 0 && tabPanels.length > 0) {
        tabButtons.forEach((btn) => {
            btn.addEventListener("click", () => {
                activateResultTab(btn.dataset.tab, false);
            });
        });

        document.querySelectorAll(".tab-jump-btn[data-jump-tab]").forEach((btn) => {
            btn.addEventListener("click", () => {
                activateResultTab(btn.dataset.jumpTab, true);
            });
        });

        const hashTarget = window.location.hash ? window.location.hash.replace("#", "") : "";
        if (hashTarget && document.getElementById(hashTarget)?.classList.contains("tab-panel")) {
            activateResultTab(hashTarget, false);
        }
    }

    // ========================================================
    // Interactive Leaflet Map, Corridor Steps & Attraction Legs
    // ========================================================
    const routeDataScript = document.getElementById("route-map-data");
    let parsedRouteData = null;
    if (routeDataScript) {
        try {
            parsedRouteData = JSON.parse(routeDataScript.textContent || "{}");
        } catch (err) {
            parsedRouteData = null;
        }
    }

    const corridorToggleBtn = document.getElementById("toggle-corridor-steps-btn");
    const corridorStepsPanel = document.getElementById("corridor-steps-panel");
    if (corridorToggleBtn && corridorStepsPanel) {
        corridorToggleBtn.addEventListener("click", () => {
            const willShow = corridorStepsPanel.hidden;
            corridorStepsPanel.hidden = !willShow;
            corridorToggleBtn.setAttribute("aria-expanded", willShow ? "true" : "false");
        });
    }

    const interactiveMapEl = document.getElementById("interactive-route-map");
    const fallbackSvgEl = document.getElementById("fallback-svg-map");
    const resetCorridorBtn = document.getElementById("reset-map-corridor-btn");
    let focusLayerGroup = null;

    function buildPinIcon(label, bgColor) {
        return L.divIcon({
            className: "custom-map-pin-wrapper",
            html: `<span class="custom-map-pin" style="background:${bgColor}">${label}</span>`,
            iconSize: [28, 28],
            iconAnchor: [14, 14],
            popupAnchor: [0, -14],
        });
    }

    if (interactiveMapEl && parsedRouteData) {
        if (typeof L === "undefined") {
            interactiveMapEl.hidden = true;
            if (fallbackSvgEl) fallbackSvgEl.hidden = false;
        } else {
            try {
                routeMapObj = L.map(interactiveMapEl, { scrollWheelZoom: false });
                L.tileLayer("https://{s}.tile.openstreetmap.org/{z}/{x}/{y}.png", {
                    maxZoom: 18,
                    attribution: "&copy; OpenStreetMap contributors",
                }).addTo(routeMapObj);

                const corridorLayerGroup = L.layerGroup().addTo(routeMapObj);
                focusLayerGroup = L.layerGroup().addTo(routeMapObj);
                const boundsCoords = [];

                const routeCoords = Array.isArray(parsedRouteData.route_coordinates)
                    ? parsedRouteData.route_coordinates.filter((pt) => Array.isArray(pt) && pt.length >= 2)
                    : [];
                if (routeCoords.length >= 2) {
                    L.polyline(routeCoords, {
                        color: "#0284c7",
                        weight: 4,
                        opacity: 0.85,
                    }).addTo(corridorLayerGroup);
                    routeCoords.forEach((pt) => boundsCoords.push([pt[0], pt[1]]));
                }

                const orig = parsedRouteData.origin_coords;
                if (orig && orig.lat != null && orig.lon != null) {
                    L.marker([orig.lat, orig.lon], { icon: buildPinIcon("A", "#0f766e") })
                        .bindPopup(`<strong>Start:</strong> ${parsedRouteData.origin_name || orig.name || "Origin"}`)
                        .addTo(corridorLayerGroup);
                    boundsCoords.push([orig.lat, orig.lon]);
                }

                const dest = parsedRouteData.destination_coords;
                if (dest && dest.lat != null && dest.lon != null) {
                    L.marker([dest.lat, dest.lon], { icon: buildPinIcon("B", "#0284c7") })
                        .bindPopup(`<strong>Destination:</strong> ${parsedRouteData.destination_name || dest.name || "Destination"}`)
                        .addTo(corridorLayerGroup);
                    boundsCoords.push([dest.lat, dest.lon]);
                }

                const stops = Array.isArray(parsedRouteData.suggested_stops) ? parsedRouteData.suggested_stops : [];
                stops.forEach((st, idx) => {
                    const slat = st.latitude ?? st.lat;
                    const slon = st.longitude ?? st.lon;
                    if (slat != null && slon != null) {
                        L.circleMarker([slat, slon], {
                            radius: 6,
                            color: "#b45309",
                            fillColor: "#f59e0b",
                            fillOpacity: 0.9,
                            weight: 2,
                        })
                            .bindPopup(
                                `<strong>Suggested Stop ${idx + 1}:</strong> ${st.place_name || st.name || "Stop"}` +
                                (st.approx_distance_from_origin_km ? `<br>~${st.approx_distance_from_origin_km} km from origin` : "")
                            )
                            .addTo(corridorLayerGroup);
                        boundsCoords.push([slat, slon]);
                    }
                });

                const recs = Array.isArray(parsedRouteData.recommendations) ? parsedRouteData.recommendations : [];
                recs.forEach((rec, idx) => {
                    if (rec && rec.lat != null && rec.lon != null) {
                        L.circleMarker([rec.lat, rec.lon], {
                            radius: 6,
                            color: "#0f766e",
                            fillColor: "#14b8a6",
                            fillOpacity: 0.92,
                            weight: 2,
                        })
                            .bindPopup(`<strong>#${idx + 1} ${rec.name}</strong><br>${rec.category || "Attraction"}`)
                            .addTo(corridorLayerGroup);
                        boundsCoords.push([rec.lat, rec.lon]);
                    }
                });

                if (boundsCoords.length > 0) {
                    routeCorridorBounds = L.latLngBounds(boundsCoords);
                    routeMapObj.fitBounds(routeCorridorBounds, { padding: [28, 28], maxZoom: 12 });
                } else {
                    routeMapObj.setView([20.5937, 78.9629], 5);
                }
            } catch (err) {
                interactiveMapEl.hidden = true;
                if (fallbackSvgEl) fallbackSvgEl.hidden = false;
            }
        }
    }

    if (resetCorridorBtn) {
        resetCorridorBtn.addEventListener("click", () => {
            if (focusLayerGroup) focusLayerGroup.clearLayers();
            if (routeMapObj && routeCorridorBounds && routeCorridorBounds.isValid()) {
                routeMapObj.fitBounds(routeCorridorBounds, { padding: [28, 28], maxZoom: 12 });
            }
            resetCorridorBtn.hidden = true;
        });
    }

    document.querySelectorAll(".focus-leg-btn[data-leg-index]").forEach((btn) => {
        btn.addEventListener("click", () => {
            const idx = Number(btn.dataset.legIndex);
            const drawer = document.getElementById(`leg-steps-${idx}`);
            if (drawer) {
                drawer.hidden = !drawer.hidden;
            }

            if (!parsedRouteData || !Array.isArray(parsedRouteData.attraction_legs)) return;
            const leg = parsedRouteData.attraction_legs[idx];
            if (!leg || !routeMapObj || !focusLayerGroup) return;

            focusLayerGroup.clearLayers();
            const legPts = [];
            if (Array.isArray(leg.polyline_coords) && leg.polyline_coords.length >= 2) {
                leg.polyline_coords.forEach((pt) => legPts.push([pt[0], pt[1]]));
                L.polyline(legPts, { color: "#0f766e", weight: 5, opacity: 0.95 }).addTo(focusLayerGroup);
            } else if (leg.from_coords && leg.to_coords) {
                legPts.push([leg.from_coords.lat, leg.from_coords.lon]);
                legPts.push([leg.to_coords.lat, leg.to_coords.lon]);
                L.polyline(legPts, { color: "#0f766e", weight: 5, opacity: 0.9, dashArray: "6 6" }).addTo(focusLayerGroup);
            }

            if (leg.from_coords && leg.from_coords.lat != null) {
                L.marker([leg.from_coords.lat, leg.from_coords.lon], { icon: buildPinIcon("1", "#0f766e") })
                    .bindPopup(`<strong>Pickup / Start:</strong> ${leg.from_name}`)
                    .addTo(focusLayerGroup);
            }
            if (leg.to_coords && leg.to_coords.lat != null) {
                L.marker([leg.to_coords.lat, leg.to_coords.lon], { icon: buildPinIcon("2", "#ea580c") })
                    .bindPopup(`<strong>Next Stop:</strong> ${leg.to_name}`)
                    .addTo(focusLayerGroup)
                    .openPopup();
            }

            if (legPts.length > 0) {
                routeMapObj.invalidateSize();
                routeMapObj.fitBounds(L.latLngBounds(legPts), { padding: [45, 45], maxZoom: 15 });
                if (resetCorridorBtn) resetCorridorBtn.hidden = false;
            }
        });
    });

    // ========================================================
    // External Cab Booking Modal (Uber & Ola Deep Links)
    // ========================================================
    const cabModal = document.getElementById("cab-modal");
    const cabModalClose = document.getElementById("cab-modal-close");
    const cabPickupDisplay = document.getElementById("cab-pickup-display");
    const cabDropoffSelect = document.getElementById("cab-dropoff-select");
    const cabUberBtn = document.getElementById("cab-uber-btn");
    const cabOlaBtn = document.getElementById("cab-ola-btn");
    const cabGmapBtn = document.getElementById("cab-gmap-btn");

    let activePickupCoords = null;
    let modalPrecomputedUrls = null;

    function findCoordsByName(placeName) {
        if (!placeName || !parsedRouteData) return null;
        const lower = placeName.toLowerCase();
        if (parsedRouteData.origin_coords && lower.includes((parsedRouteData.origin_name || "").toLowerCase())) {
            return parsedRouteData.origin_coords;
        }
        if (parsedRouteData.destination_coords && lower === (parsedRouteData.destination_name || "").toLowerCase()) {
            return parsedRouteData.destination_coords;
        }
        const recs = Array.isArray(parsedRouteData.recommendations) ? parsedRouteData.recommendations : [];
        for (const rec of recs) {
            if (rec && rec.name && lower.includes(rec.name.toLowerCase()) && rec.lat != null && rec.lon != null) {
                return { lat: rec.lat, lon: rec.lon, display_name: `${rec.name}, ${parsedRouteData.destination_name || ""}` };
            }
        }
        return null;
    }

    function buildCabUrlsClient(pickupName, dropoffName, pCoords, dCoords) {
        const uberParams = new URLSearchParams();
        uberParams.set("action", "setPickup");
        if (pCoords && pCoords.lat != null && pCoords.lon != null) {
            uberParams.set("pickup[latitude]", String(pCoords.lat));
            uberParams.set("pickup[longitude]", String(pCoords.lon));
            uberParams.set("pickup[nickname]", pickupName || "Pickup Point");
            uberParams.set("pickup[formatted_address]", pCoords.display_name || pickupName || "Pickup Point");
        } else {
            uberParams.set("pickup", "my_location");
        }
        if (dCoords && dCoords.lat != null && dCoords.lon != null) {
            uberParams.set("dropoff[latitude]", String(dCoords.lat));
            uberParams.set("dropoff[longitude]", String(dCoords.lon));
            uberParams.set("dropoff[nickname]", dropoffName || "Destination");
            uberParams.set("dropoff[formatted_address]", dCoords.display_name || dropoffName || "Destination");
        } else if (dropoffName) {
            uberParams.set("dropoff[nickname]", dropoffName);
            uberParams.set("dropoff[formatted_address]", dropoffName);
        }

        const olaParams = new URLSearchParams();
        olaParams.set("dsw", "yes");
        if (pCoords && pCoords.lat != null && pCoords.lon != null) {
            olaParams.set("lat", String(pCoords.lat));
            olaParams.set("lng", String(pCoords.lon));
        }
        if (pickupName) olaParams.set("address", pickupName);
        if (dCoords && dCoords.lat != null && dCoords.lon != null) {
            olaParams.set("drop_lat", String(dCoords.lat));
            olaParams.set("drop_lng", String(dCoords.lon));
        }
        if (dropoffName) olaParams.set("drop_address", dropoffName);

        const gmapParams = new URLSearchParams();
        gmapParams.set("api", "1");
        if (pickupName) gmapParams.set("origin", pickupName);
        if (dropoffName) gmapParams.set("destination", dropoffName);
        gmapParams.set("travelmode", "driving");

        return {
            uberUrl: `https://m.uber.com/ul/?${uberParams.toString()}`,
            olaUrl: `https://book.olacabs.com/?${olaParams.toString()}`,
            gmapUrl: `https://www.google.com/maps/dir/?${gmapParams.toString()}`,
        };
    }

    function updateModalProviderLinks() {
        if (!cabDropoffSelect || !cabUberBtn || !cabOlaBtn || !cabGmapBtn) return;
        const pickupName = cabPickupDisplay ? cabPickupDisplay.value.trim() : "";
        const selectedOpt = cabDropoffSelect.options[cabDropoffSelect.selectedIndex];
        const dropoffName = selectedOpt ? selectedOpt.value : "";

        if (modalPrecomputedUrls && modalPrecomputedUrls.dropoff === dropoffName) {
            cabUberBtn.href = modalPrecomputedUrls.uberUrl;
            cabOlaBtn.href = modalPrecomputedUrls.olaUrl;
            cabGmapBtn.href = modalPrecomputedUrls.gmapUrl;
            return;
        }

        let dCoords = null;
        if (selectedOpt && selectedOpt.dataset.lat && selectedOpt.dataset.lon) {
            dCoords = {
                lat: selectedOpt.dataset.lat,
                lon: selectedOpt.dataset.lon,
                display_name: dropoffName,
            };
        } else {
            dCoords = findCoordsByName(dropoffName);
        }

        const urls = buildCabUrlsClient(pickupName, dropoffName, activePickupCoords, dCoords);
        cabUberBtn.href = urls.uberUrl;
        cabOlaBtn.href = urls.olaUrl;
        cabGmapBtn.href = urls.gmapUrl;
    }

    function populateCabDropoffOptions(preferredDropoff, dropLat, dropLon) {
        if (!cabDropoffSelect) return;
        cabDropoffSelect.innerHTML = "";
        const seen = new Set();

        function appendOption(label, value, lat, lon) {
            if (!value || seen.has(value)) return;
            seen.add(value);
            const opt = document.createElement("option");
            opt.value = value;
            opt.textContent = label;
            if (lat != null && lat !== "" && lon != null && lon !== "") {
                opt.dataset.lat = String(lat);
                opt.dataset.lon = String(lon);
            }
            cabDropoffSelect.appendChild(opt);
        }

        if (preferredDropoff) {
            appendOption(preferredDropoff, preferredDropoff, dropLat, dropLon);
        }
        if (parsedRouteData && parsedRouteData.destination_name) {
            const dc = parsedRouteData.destination_coords || {};
            appendOption(`${parsedRouteData.destination_name} (Main Destination)`, parsedRouteData.destination_name, dc.lat, dc.lon);
        }
        if (parsedRouteData && Array.isArray(parsedRouteData.recommendations)) {
            parsedRouteData.recommendations.forEach((rec) => {
                if (rec && rec.name) {
                    const full = parsedRouteData.destination_name
                        ? `${rec.name}, ${parsedRouteData.destination_name}`
                        : rec.name;
                    appendOption(`${rec.name} (${rec.category || "Attraction"})`, full, rec.lat, rec.lon);
                }
            });
        }
        if (cabDropoffSelect.options.length === 0) {
            appendOption("Destination", "Destination", "", "");
        }
        if (preferredDropoff) {
            cabDropoffSelect.value = preferredDropoff;
        }
    }

    function closeCabModal() {
        if (!cabModal) return;
        cabModal.hidden = true;
        document.body.style.overflow = "";
    }

    if (cabModal) {
        document.querySelectorAll(".open-cab-modal-btn").forEach((btn) => {
            btn.addEventListener("click", () => {
                const pickup = btn.dataset.pickup || (parsedRouteData && parsedRouteData.origin_name) || "Current Location";
                const dropoff = btn.dataset.dropoff || (parsedRouteData && parsedRouteData.destination_name) || "Destination";
                const uberUrl = btn.dataset.uberUrl && btn.dataset.uberUrl !== "#" ? btn.dataset.uberUrl : "";
                const olaUrl = btn.dataset.olaUrl && btn.dataset.olaUrl !== "#" ? btn.dataset.olaUrl : "";
                const gmapUrl = btn.dataset.gmapUrl && btn.dataset.gmapUrl !== "#" ? btn.dataset.gmapUrl : "";

                if (cabPickupDisplay) cabPickupDisplay.value = pickup;
                activePickupCoords = findCoordsByName(pickup);
                modalPrecomputedUrls = (uberUrl && olaUrl)
                    ? { dropoff, uberUrl, olaUrl, gmapUrl: gmapUrl || "#" }
                    : null;

                populateCabDropoffOptions(dropoff, btn.dataset.dropLat, btn.dataset.dropLon);
                updateModalProviderLinks();
                cabModal.hidden = false;
                document.body.style.overflow = "hidden";
            });
        });

        if (cabDropoffSelect) {
            cabDropoffSelect.addEventListener("change", updateModalProviderLinks);
        }
        if (cabModalClose) {
            cabModalClose.addEventListener("click", closeCabModal);
        }
        cabModal.addEventListener("click", (event) => {
            if (event.target === cabModal) {
                closeCabModal();
            }
        });
        document.addEventListener("keydown", (event) => {
            if (event.key === "Escape" && !cabModal.hidden) {
                closeCabModal();
            }
        });
    }

    // ========================================================
    // Category Filter Pills (Hotels, Food, Things To Do)
    // ========================================================
    document.querySelectorAll(".filter-pills-bar[data-filter-group]").forEach((bar) => {
        const panel = bar.closest(".itinerary-panel, .tab-panel") || document;
        const buttons = Array.from(bar.querySelectorAll(".filter-pill[data-filter-value]"));
        const cards = Array.from(panel.querySelectorAll(".filter-target-card[data-filter-category]"));

        buttons.forEach((btn) => {
            btn.addEventListener("click", () => {
                const chosen = (btn.dataset.filterValue || "all").toLowerCase();
                buttons.forEach((b) => b.classList.toggle("active", b === btn));

                cards.forEach((card) => {
                    const cat = (card.dataset.filterCategory || "").toLowerCase();
                    if (chosen === "all") {
                        card.hidden = false;
                    } else if (chosen === "mid-range hotels" && (cat === "hotel" || cat.includes("mid-range") || cat === "moderate")) {
                        card.hidden = false;
                    } else {
                        card.hidden = !(cat === chosen || cat.includes(chosen));
                    }
                });
            });
        });
    });

    // ========================================================
    // Interactive Hotel/Stay Anchor Distance & Directions for Food Shops
    // ========================================================
    const anchorSelect = document.getElementById("food-anchor-hotel-select");
    if (anchorSelect) {
        function haversineKmClient(lat1, lon1, lat2, lon2) {
            const toRad = (deg) => (deg * Math.PI) / 180;
            const R = 6371.0;
            const dLat = toRad(lat2 - lat1);
            const dLon = toRad(lon2 - lon1);
            const a =
                Math.sin(dLat / 2) * Math.sin(dLat / 2) +
                Math.cos(toRad(lat1)) * Math.cos(toRad(lat2)) * Math.sin(dLon / 2) * Math.sin(dLon / 2);
            return 2 * R * Math.asin(Math.min(1, Math.sqrt(a)));
        }

        function refreshFoodShopDistances() {
            const selectedOpt = anchorSelect.options[anchorSelect.selectedIndex];
            if (!selectedOpt) return;
            const anchorName = (selectedOpt.value || "").trim();
            const aLat = parseFloat(selectedOpt.dataset.lat);
            const aLon = parseFloat(selectedOpt.dataset.lon);
            const hasAnchorCoords = Number.isFinite(aLat) && Number.isFinite(aLon);
            const originParam = hasAnchorCoords ? `${aLat},${aLon}` : anchorName;

            document.querySelectorAll(".food-shop-card").forEach((card) => {
                const shopName = (card.dataset.shopName || "").trim();
                const shopArea = (card.dataset.shopArea || "").trim();
                const sLat = parseFloat(card.dataset.shopLat);
                const sLon = parseFloat(card.dataset.shopLon);
                const hasShopCoords = Number.isFinite(sLat) && Number.isFinite(sLon);

                const distEl = card.querySelector(".food-distance-text");
                if (distEl) {
                    if (hasAnchorCoords && hasShopCoords) {
                        const km = haversineKmClient(aLat, aLon, sLat, sLon).toFixed(1);
                        distEl.textContent = `${km} km from ${anchorName}`;
                    } else {
                        distEl.textContent = shopArea ? `Near ${shopArea} (check map)` : "Check distance on map";
                    }
                }

                const dirBtn = card.querySelector(".food-dir-btn");
                if (dirBtn) {
                    const destParam = hasShopCoords ? `${sLat},${sLon}` : `${shopName}, ${shopArea}`.replace(/,\s*$/, "");
                    const params = new URLSearchParams({
                        api: "1",
                        origin: originParam,
                        destination: destParam,
                        travelmode: "driving",
                    });
                    dirBtn.href = `https://www.google.com/maps/dir/?${params.toString()}`;
                }
            });
        }

        anchorSelect.addEventListener("change", refreshFoodShopDistances);
        refreshFoodShopDistances();
    }
});

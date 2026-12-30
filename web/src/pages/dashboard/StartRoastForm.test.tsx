import { cleanup, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";

import { ApiError } from "@/lib/api";
import type { BeanProfile, BeanProfileInput, RoastProfile } from "@/lib/types";
import * as beanProfileDraft from "./beanProfileDraft";
import { FIXTURE_BEAN_PROFILES, FIXTURE_KOKE } from "./beanProfileFixture";
import { StartRoastForm } from "./StartRoastForm";

afterEach(cleanup);

/** Fill the two required bean fields + weight; defaults cover the rest. */
function fillMinimum() {
  fireEvent.change(screen.getByTestId("start-roast-name"), { target: { value: "Morning batch" } });
  fireEvent.change(screen.getByTestId("start-roast-bean_origin"), {
    target: { value: "Ethiopia Guji" },
  });
  fireEvent.change(screen.getByTestId("start-roast-bean_weight_grams"), {
    target: { value: "250" },
  });
}

describe("StartRoastForm", () => {
  it("renders with the profile defaults pre-filled", () => {
    render(<StartRoastForm onStart={vi.fn()} />);
    expect(screen.getByTestId("start-roast-charge_guidance_min_c")).toHaveValue(170);
    expect(screen.getByTestId("start-roast-charge_guidance_max_c")).toHaveValue(200);
    expect(screen.getByTestId("start-roast-initial_heat_percent")).toHaveValue(70);
    expect(screen.getByTestId("start-roast-initial_fan_percent")).toHaveValue(40);
    expect(screen.getByTestId("start-roast-target_drop_temp_c")).toHaveValue(195);
    expect(screen.getByTestId("start-roast-target_development_percent")).toHaveValue(15);
  });

  it("warns that starting commands real heat", () => {
    render(<StartRoastForm onStart={vi.fn()} />);
    expect(screen.getByTestId("start-roast-heat-note")).toHaveTextContent(/real heat/i);
  });

  it("submits the assembled profile with parsed numeric + null varietal", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.submit(screen.getByTestId("start-roast-form"));

    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    const profile = onStart.mock.calls[0][0] as RoastProfile;
    expect(profile).toEqual({
      name: "Morning batch",
      bean_origin: "Ethiopia Guji",
      bean_varietal: null,
      // #164 identity fields take their unset / single-origin defaults.
      country: null,
      farm: null,
      bean_species: null,
      is_blend: false,
      description: null,
      // #291 metadata fields take their unset defaults.
      processing: null,
      altitude_m: null,
      // #315 product URL takes its unset default.
      source_url: null,
      bean_weight_grams: 250,
      charge_guidance_min_c: 170,
      charge_guidance_max_c: 200,
      initial_heat_percent: 70,
      initial_fan_percent: 40,
      target_drop_temp_c: 195,
      target_development_percent: 15,
      // #1135: blank expected first crack = the config default.
      first_crack_bean_temp_c: null,
    });
  });

  it("carries an entered expected first crack into the started profile (#1135)", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.change(screen.getByTestId("start-roast-first_crack_bean_temp_c"), {
      target: { value: "179.5" },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    const profile = onStart.mock.calls[0][0] as RoastProfile;
    expect(profile.first_crack_bean_temp_c).toBe(179.5);
  });

  it("blocks start on an out-of-range expected first crack (#1135)", () => {
    const onStart = vi.fn();
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.change(screen.getByTestId("start-roast-first_crack_bean_temp_c"), {
      target: { value: "150" },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    expect(onStart).not.toHaveBeenCalled();
    expect(screen.getByText("160–195 °C, or blank.")).toBeInTheDocument();
  });

  it("renders the bean-identity fields and the blend toggle (#164)", () => {
    render(<StartRoastForm onStart={vi.fn()} />);
    expect(screen.getByTestId("start-roast-country")).toBeInTheDocument();
    expect(screen.getByTestId("start-roast-farm")).toBeInTheDocument();
    expect(screen.getByTestId("start-roast-bean_species")).toBeInTheDocument();
    expect(screen.getByTestId("start-roast-description")).toBeInTheDocument();
    expect(screen.getByTestId("start-roast-is_blend")).not.toBeChecked();
  });

  it("passes the bean-identity fields through when provided (#164)", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.change(screen.getByTestId("start-roast-country"), { target: { value: "Ethiopia" } });
    fireEvent.change(screen.getByTestId("start-roast-farm"), {
      target: { value: "Gedeb — Worka Sakaro" },
    });
    fireEvent.change(screen.getByTestId("start-roast-bean_species"), {
      target: { value: "arabica" },
    });
    fireEvent.change(screen.getByTestId("start-roast-description"), {
      target: { value: "Washed; jasmine, bergamot." },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    const profile = onStart.mock.calls[0][0] as RoastProfile;
    expect(profile.country).toBe("Ethiopia");
    expect(profile.farm).toBe("Gedeb — Worka Sakaro");
    expect(profile.bean_species).toBe("arabica");
    expect(profile.description).toBe("Washed; jasmine, bergamot.");
    expect(profile.is_blend).toBe(false);
  });

  it("the blend toggle sets is_blend and hints secondaries go in the description (#164)", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    const toggle = screen.getByTestId("start-roast-is_blend");
    fireEvent.click(toggle);
    expect(toggle).toBeChecked();
    expect(screen.getAllByText(/secondary beans/i).length).toBeGreaterThan(0);
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    expect((onStart.mock.calls[0][0] as RoastProfile).is_blend).toBe(true);
  });

  it("renders the processing + altitude metadata inputs (#291)", () => {
    render(<StartRoastForm onStart={vi.fn()} />);
    expect(screen.getByTestId("start-roast-processing")).toBeInTheDocument();
    expect(screen.getByTestId("start-roast-altitude_m")).toBeInTheDocument();
  });

  it("passes processing + altitude through when provided (#291)", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.change(screen.getByTestId("start-roast-processing"), {
      target: { value: "natural" },
    });
    fireEvent.change(screen.getByTestId("start-roast-altitude_m"), {
      target: { value: "2100" },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    const profile = onStart.mock.calls[0][0] as RoastProfile;
    expect(profile.processing).toBe("natural");
    expect(profile.altitude_m).toBe(2100);
  });

  it("leaves processing + altitude null when blank (#291)", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    const profile = onStart.mock.calls[0][0] as RoastProfile;
    expect(profile.processing).toBeNull();
    expect(profile.altitude_m).toBeNull();
  });

  it("rejects an out-of-range altitude (#291)", () => {
    const onStart = vi.fn();
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.change(screen.getByTestId("start-roast-altitude_m"), {
      target: { value: "21000" },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    expect(screen.getByTestId("start-roast-altitude_m-error")).toBeInTheDocument();
    expect(onStart).not.toHaveBeenCalled();
  });

  it("passes a well-formed product URL through when provided (#315)", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.change(screen.getByTestId("start-roast-source_url"), {
      target: { value: "https://redber.co.uk/products/ethiopia-yirgacheffe-koke" },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    expect((onStart.mock.calls[0][0] as RoastProfile).source_url).toBe(
      "https://redber.co.uk/products/ethiopia-yirgacheffe-koke",
    );
  });

  it("leaves source_url null when blank (#315)", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    expect((onStart.mock.calls[0][0] as RoastProfile).source_url).toBeNull();
  });

  it.each([
    ["plain non-URL", "not-a-url"],
    ["embedded userinfo (credential)", "https://user:pass@example.com/bean"],
  ])("rejects a malformed product URL (%s) and does not start (#315/#347)", (_label, value) => {
    const onStart = vi.fn();
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.change(screen.getByTestId("start-roast-source_url"), {
      target: { value },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    expect(screen.getByTestId("start-roast-source_url-error")).toBeInTheDocument();
    expect(onStart).not.toHaveBeenCalled();
  });

  it("passes an optional varietal through when provided", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.change(screen.getByTestId("start-roast-bean_varietal"), {
      target: { value: "Heirloom" },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    expect((onStart.mock.calls[0][0] as RoastProfile).bean_varietal).toBe("Heirloom");
  });

  it("rejects missing required fields and does not call the API", () => {
    const onStart = vi.fn();
    render(<StartRoastForm onStart={onStart} />);
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    expect(screen.getByTestId("start-roast-name-error")).toBeInTheDocument();
    expect(screen.getByTestId("start-roast-bean_origin-error")).toBeInTheDocument();
    expect(onStart).not.toHaveBeenCalled();
  });

  it("pre-fills the per-roast charge weight (#303) and rejects clearing it", () => {
    const onStart = vi.fn();
    render(<StartRoastForm onStart={onStart} />);
    // #303: the charge weight is pre-filled (default 250 g) — distinct from the
    // saved profile's default_bean_weight_grams; adjustable per roast.
    expect(screen.getByTestId("start-roast-bean_weight_grams")).toHaveValue(250);
    fillMinimum();
    fireEvent.change(screen.getByTestId("start-roast-bean_weight_grams"), {
      target: { value: "" },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    expect(screen.getByTestId("start-roast-bean_weight_grams-error")).toBeInTheDocument();
    expect(onStart).not.toHaveBeenCalled();
  });

  it("rejects an out-of-range percent (heat > 100)", () => {
    const onStart = vi.fn();
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.change(screen.getByTestId("start-roast-initial_heat_percent"), {
      target: { value: "150" },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    expect(screen.getByTestId("start-roast-initial_heat_percent-error")).toBeInTheDocument();
    expect(onStart).not.toHaveBeenCalled();
  });

  it("rejects a non-positive weight", () => {
    const onStart = vi.fn();
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.change(screen.getByTestId("start-roast-bean_weight_grams"), {
      target: { value: "0" },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    expect(screen.getByTestId("start-roast-bean_weight_grams-error")).toBeInTheDocument();
    expect(onStart).not.toHaveBeenCalled();
  });

  it("rejects charge min > max", () => {
    const onStart = vi.fn();
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.change(screen.getByTestId("start-roast-charge_guidance_min_c"), {
      target: { value: "210" },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    expect(screen.getByTestId("start-roast-charge_guidance_max_c-error")).toHaveTextContent(
      /above min/i,
    );
    expect(onStart).not.toHaveBeenCalled();
  });

  it("rejects charge min == max (the equality / >= path)", () => {
    const onStart = vi.fn();
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    // Both set to the same in-range value: 200 == 200 must be rejected.
    fireEvent.change(screen.getByTestId("start-roast-charge_guidance_min_c"), {
      target: { value: "200" },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    expect(screen.getByTestId("start-roast-charge_guidance_max_c-error")).toHaveTextContent(
      /above min/i,
    );
    expect(onStart).not.toHaveBeenCalled();
  });

  it.each([
    ["charge_guidance_min_c", "90"],
    ["charge_guidance_max_c", "260"],
    ["target_drop_temp_c", "2050"],
  ] as const)("rejects an out-of-range Celsius temperature on %s (=%s)", (field, value) => {
    const onStart = vi.fn();
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.change(screen.getByTestId(`start-roast-${field}`), { target: { value } });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    expect(screen.getByTestId(`start-roast-${field}-error`)).toBeInTheDocument();
    expect(onStart).not.toHaveBeenCalled();
  });

  it("accepts temperatures at the inclusive Celsius bounds (100 and 240)", async () => {
    const onStart = vi.fn().mockResolvedValue(undefined);
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.change(screen.getByTestId("start-roast-charge_guidance_min_c"), {
      target: { value: "100" },
    });
    fireEvent.change(screen.getByTestId("start-roast-charge_guidance_max_c"), {
      target: { value: "240" },
    });
    fireEvent.change(screen.getByTestId("start-roast-target_drop_temp_c"), {
      target: { value: "240" },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    const profile = onStart.mock.calls[0][0] as RoastProfile;
    expect(profile.charge_guidance_min_c).toBe(100);
    expect(profile.charge_guidance_max_c).toBe(240);
    expect(profile.target_drop_temp_c).toBe(240);
  });

  it("rejects development percent at the lower 0 boundary (exclusive)", () => {
    const onStart = vi.fn();
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.change(screen.getByTestId("start-roast-target_development_percent"), {
      target: { value: "0" },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    expect(screen.getByTestId("start-roast-target_development_percent-error")).toBeInTheDocument();
    expect(onStart).not.toHaveBeenCalled();
  });

  it("rejects development percent at the 100 boundary (exclusive)", () => {
    const onStart = vi.fn();
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.change(screen.getByTestId("start-roast-target_development_percent"), {
      target: { value: "100" },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    expect(screen.getByTestId("start-roast-target_development_percent-error")).toBeInTheDocument();
    expect(onStart).not.toHaveBeenCalled();
  });

  it("shows an inline 409 conflict error without crashing", async () => {
    const onStart = vi.fn().mockRejectedValue(new ApiError(409, "a roast is already active"));
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(screen.getByTestId("start-roast-error")).toBeInTheDocument());
    expect(screen.getByTestId("start-roast-error")).toHaveTextContent(/already active/i);
    // The form is still interactive (button re-enabled) — no double-submit lock-up.
    expect(screen.getByTestId("start-roast-submit")).toBeEnabled();
  });

  it("surfaces a non-409 API error inline", async () => {
    const onStart = vi.fn().mockRejectedValue(new ApiError(500, "boom"));
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(screen.getByTestId("start-roast-error")).toHaveTextContent("boom"));
  });

  it("disables the submit button while a submit is in flight and re-enables after", async () => {
    let resolve: (v: unknown) => void = () => {};
    const onStart = vi.fn().mockReturnValue(new Promise((r) => (resolve = r)));
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(screen.getByTestId("start-roast-submit")).toBeDisabled());

    // A second submit while in flight must not call the API again.
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    expect(onStart).toHaveBeenCalledTimes(1);

    resolve(undefined);
    await waitFor(() => expect(screen.getByTestId("start-roast-submit")).toBeEnabled());
  });
});

/** Wire the bean-profile library so the dropdown + modals render. */
function renderWithLibrary(overrides: Partial<Parameters<typeof StartRoastForm>[0]> = {}) {
  const onStart = vi.fn().mockResolvedValue(undefined);
  const onCreateProfile = vi.fn(
    async (input: BeanProfileInput): Promise<BeanProfile> => ({
      ...input,
      id: "created-id",
      created_at: "t",
      updated_at: "t",
    }),
  );
  const onUpdateProfile = vi.fn(
    async (id: string, input: BeanProfileInput): Promise<BeanProfile> => ({
      ...input,
      id,
      created_at: "t",
      updated_at: "t",
    }),
  );
  const onArchiveProfile = vi.fn(async (id: string) => ({ id, result: "archived" as const }));
  render(
    <StartRoastForm
      onStart={onStart}
      profiles={FIXTURE_BEAN_PROFILES}
      onCreateProfile={onCreateProfile}
      onUpdateProfile={onUpdateProfile}
      onArchiveProfile={onArchiveProfile}
      {...overrides}
    />,
  );
  return { onStart, onCreateProfile, onUpdateProfile, onArchiveProfile };
}

describe("StartRoastForm — bean-profile library (#303)", () => {
  it("shows the dropdown only when the CRUD callbacks are wired", () => {
    render(<StartRoastForm onStart={vi.fn()} />);
    expect(screen.queryByTestId("bean-profile-picker")).toBeNull();
    cleanup();
    renderWithLibrary();
    expect(screen.getByTestId("bean-profile-picker")).toBeInTheDocument();
  });

  it("selecting a profile FILLS the form fields + pre-fills the per-roast weight", () => {
    renderWithLibrary();
    fireEvent.change(screen.getByTestId("bean-profile-select"), {
      target: { value: FIXTURE_KOKE.id },
    });
    // Identity fills from the selected profile — assert EVERY mapped field so
    // dropping one from draftFromBeanProfile regresses (not just a representative few).
    expect(screen.getByTestId("start-roast-name")).toHaveValue(FIXTURE_KOKE.name);
    expect(screen.getByTestId("start-roast-bean_origin")).toHaveValue(FIXTURE_KOKE.bean_origin);
    expect(screen.getByTestId("start-roast-country")).toHaveValue("Ethiopia");
    expect(screen.getByTestId("start-roast-farm")).toHaveValue("Koke Washing Station");
    expect(screen.getByTestId("start-roast-bean_species")).toHaveValue("arabica");
    expect(screen.getByTestId("start-roast-bean_varietal")).toHaveValue("Dega, Kudhume, Wolisho");
    expect(screen.getByTestId("start-roast-processing")).toHaveValue("natural");
    expect(screen.getByTestId("start-roast-altitude_m")).toHaveValue(1885);
    expect(screen.getByTestId("start-roast-source_url")).toHaveValue(FIXTURE_KOKE.source_url);
    expect(screen.getByTestId("start-roast-description")).toHaveValue(FIXTURE_KOKE.description);
    // Roast targets fill too.
    expect(screen.getByTestId("start-roast-charge_guidance_min_c")).toHaveValue(170);
    expect(screen.getByTestId("start-roast-charge_guidance_max_c")).toHaveValue(200);
    expect(screen.getByTestId("start-roast-initial_heat_percent")).toHaveValue(100);
    expect(screen.getByTestId("start-roast-initial_fan_percent")).toHaveValue(30);
    expect(screen.getByTestId("start-roast-target_drop_temp_c")).toHaveValue(190);
    expect(screen.getByTestId("start-roast-target_development_percent")).toHaveValue(13);
    // The per-roast charge weight pre-fills from default_bean_weight_grams.
    expect(screen.getByTestId("start-roast-bean_weight_grams")).toHaveValue(250);
  });

  it("starts a roast with the selected profile + an adjusted per-roast weight", async () => {
    const { onStart } = renderWithLibrary();
    fireEvent.change(screen.getByTestId("bean-profile-select"), {
      target: { value: FIXTURE_KOKE.id },
    });
    // Operator adjusts the per-roast weight (200 g of the same bean).
    fireEvent.change(screen.getByTestId("start-roast-bean_weight_grams"), {
      target: { value: "200" },
    });
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    const profile = onStart.mock.calls[0][0] as RoastProfile;
    expect(profile.bean_origin).toBe("Ethiopia");
    expect(profile.bean_weight_grams).toBe(200);
    // The start contract is the RoastProfile shape — no default_bean_weight_grams.
    expect("default_bean_weight_grams" in profile).toBe(false);
  });

  it("opens the add modal and creates a profile, then selects it", async () => {
    const { onCreateProfile } = renderWithLibrary();
    fireEvent.click(screen.getByTestId("bean-profile-add-button"));
    expect(screen.getByTestId("bean-profile-modal")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("bean-profile-name"), {
      target: { value: "New roast profile" },
    });
    fireEvent.change(screen.getByTestId("bean-profile-bean_origin"), {
      target: { value: "Kenya" },
    });
    fireEvent.submit(screen.getByTestId("bean-profile-form"));
    await waitFor(() => expect(onCreateProfile).toHaveBeenCalledTimes(1));
    // The modal closes and the new profile fills the form.
    await waitFor(() => expect(screen.queryByTestId("bean-profile-modal")).toBeNull());
    expect(screen.getByTestId("start-roast-name")).toHaveValue("New roast profile");
  });

  it("opens the edit modal for the selected profile and updates it (future roasts only)", async () => {
    const { onUpdateProfile } = renderWithLibrary();
    fireEvent.change(screen.getByTestId("bean-profile-select"), {
      target: { value: FIXTURE_KOKE.id },
    });
    fireEvent.click(screen.getByTestId("bean-profile-edit-button"));
    expect(screen.getByTestId("bean-profile-modal")).toBeInTheDocument();
    fireEvent.change(screen.getByTestId("bean-profile-target_development_percent"), {
      target: { value: "16" },
    });
    fireEvent.submit(screen.getByTestId("bean-profile-form"));
    await waitFor(() => expect(onUpdateProfile).toHaveBeenCalledTimes(1));
    expect(onUpdateProfile.mock.calls[0][0]).toBe(FIXTURE_KOKE.id);
    expect(onUpdateProfile.mock.calls[0][1].target_development_percent).toBe(16);
  });

  it("archives the selected profile, then clears the selection + disables Edit", async () => {
    // Covers the StartRoastForm wiring (onArchive={mode==="edit" ? handleArchive :
    // undefined}) — only the isolated BeanProfileModal test exercised archive before.
    const { onArchiveProfile } = renderWithLibrary();
    fireEvent.change(screen.getByTestId("bean-profile-select"), {
      target: { value: FIXTURE_KOKE.id },
    });
    // Pre-condition: the selection points at the profile and Edit is enabled.
    expect(screen.getByTestId("bean-profile-select")).toHaveValue(FIXTURE_KOKE.id);
    expect(screen.getByTestId("bean-profile-edit-button")).toBeEnabled();

    fireEvent.click(screen.getByTestId("bean-profile-edit-button"));
    expect(screen.getByTestId("bean-profile-modal")).toBeInTheDocument();
    fireEvent.click(screen.getByTestId("bean-profile-archive"));
    await waitFor(() => expect(onArchiveProfile).toHaveBeenCalledWith(FIXTURE_KOKE.id));
    // The modal closes after a successful archive.
    await waitFor(() => expect(screen.queryByTestId("bean-profile-modal")).toBeNull());

    // The selection must no longer point at the archived id (the <select> resets to
    // "" / manual entry) and the Edit button is disabled — picker + Edit stay
    // consistent with the now-shorter list, never a stale no-op selection.
    await waitFor(() => expect(screen.getByTestId("bean-profile-select")).toHaveValue(""));
    expect(screen.getByTestId("bean-profile-edit-button")).toBeDisabled();
  });

  it("does not offer Archive in the add modal (no profile to archive)", () => {
    renderWithLibrary();
    fireEvent.click(screen.getByTestId("bean-profile-add-button"));
    expect(screen.getByTestId("bean-profile-modal")).toBeInTheDocument();
    // The add modal never renders the archive affordance (onArchive is undefined
    // for mode==="add" even though onArchiveProfile is wired).
    expect(screen.queryByTestId("bean-profile-archive")).toBeNull();
  });
});

describe("StartRoastForm — clears provenance on edit (#627 Codex round-2)", () => {
  // The draft-from-URL flow isn't wired into the FE yet (#627b): there is no
  // way to seed the draft with field_sources/field_evidence via this form's
  // props (a saved BeanProfile/RoastProfile never carries them —
  // draftFromBeanProfile deliberately never copies them across), so a
  // visible "badge disappears on edit" assertion isn't reachable through
  // this component today. Instead, spy on the shared `withFieldEdited`
  // helper (its clearing behaviour is exhaustively unit-tested in
  // beanProfileDraft.test.ts) to prove the REAL onChange/onBlendChange
  // closures delegate to it for every field — spyOn wraps without
  // stubbing, so the real clearing logic still runs.
  it("delegates a text/select field edit to withFieldEdited with the field name + new value", () => {
    const spy = vi.spyOn(beanProfileDraft, "withFieldEdited");
    render(<StartRoastForm onStart={vi.fn()} />);
    fireEvent.change(screen.getByTestId("start-roast-processing"), {
      target: { value: "washed" },
    });
    expect(spy).toHaveBeenCalledWith(expect.anything(), "processing", "washed");
  });

  it("delegates the blend-toggle edit to withFieldEdited with is_blend + the new boolean", () => {
    const spy = vi.spyOn(beanProfileDraft, "withFieldEdited");
    render(<StartRoastForm onStart={vi.fn()} />);
    fireEvent.click(screen.getByTestId("start-roast-is_blend"));
    expect(spy).toHaveBeenCalledWith(expect.anything(), "is_blend", true);
  });
});

describe("StartRoastForm saved first crack (#1135)", () => {
  it("a saved profile's expected first crack fills the form and reaches the roast", async () => {
    const saved: BeanProfile = { ...FIXTURE_KOKE, first_crack_bean_temp_c: 172 };
    const { onStart } = renderWithLibrary({ profiles: [saved] });
    fireEvent.change(screen.getByTestId("bean-profile-select"), {
      target: { value: saved.id },
    });
    expect(screen.getByTestId("start-roast-first_crack_bean_temp_c")).toHaveValue(172);
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(1));
    const profile = onStart.mock.calls[0][0] as RoastProfile;
    expect(profile.first_crack_bean_temp_c).toBe(172);
  });
});


describe("E1m form provenance", () => {
  it.each([
    { testRun: true },
    { onTestRunChange: vi.fn() },
  ])("rejects an incomplete controlled marker pair: %o", (props) => {
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => undefined);
    try {
      expect(() => render(<StartRoastForm onStart={vi.fn()} {...props} />)).toThrow(
        "testRun and onTestRunChange must be provided together.",
      );
    } finally {
      consoleError.mockRestore();
    }
  });

  it("renders a controlled pair and reports explicit choice changes", () => {
    const onTestRunChange = vi.fn();
    const { rerender } = render(<StartRoastForm onStart={vi.fn()} testRun={true} onTestRunChange={onTestRunChange} />);
    const checkbox = screen.getByRole("checkbox", { name: "Test run (for example a dry run)" });
    expect(checkbox).toBeChecked();
    fireEvent.click(checkbox);
    expect(onTestRunChange).toHaveBeenCalledWith(false);
    rerender(<StartRoastForm onStart={vi.fn()} testRun={false} onTestRunChange={onTestRunChange} />);
    expect(checkbox).not.toBeChecked();
  });

  it("locks the captured choice until a pending start rejects", async () => {
    let rejectStart!: (reason: Error) => void;
    const onStart = vi.fn((_profile: RoastProfile, _testRun: boolean) => new Promise<unknown>((_resolve, reject) => {
      rejectStart = reject;
    }));
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    const checkbox = screen.getByRole("checkbox", { name: "Test run (for example a dry run)" });
    expect(checkbox).toHaveAccessibleDescription("Recorded with this run; cannot be changed after start.");
    fireEvent.click(checkbox);
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    expect(checkbox).toBeDisabled();
    expect(checkbox).toBeChecked();
    expect(onStart).toHaveBeenCalledTimes(1);
    expect(onStart.mock.calls[0][1]).toBe(true);
    expect(onStart.mock.calls[0][0]).not.toHaveProperty("test_run");
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    expect(onStart).toHaveBeenCalledTimes(1);
    rejectStart(new Error("pending request rejected"));
    await screen.findByText("pending request rejected");
    expect(checkbox).toBeEnabled();
    expect(checkbox).toBeChecked();
    fireEvent.click(checkbox);
    expect(checkbox).not.toBeChecked();
  });

  it("locks the marker behind the profile modal and retains it after cancel", () => {
    renderWithLibrary();
    const checkbox = screen.getByRole("checkbox", { name: "Test run (for example a dry run)" });
    fireEvent.click(checkbox);
    fireEvent.click(screen.getByTestId("bean-profile-add-button"));
    expect(screen.getByTestId("bean-profile-modal")).toBeInTheDocument();
    expect(checkbox).toBeDisabled();
    expect(checkbox).toBeChecked();
    fireEvent.click(screen.getByTestId("bean-profile-cancel"));
    expect(screen.queryByTestId("bean-profile-modal")).not.toBeInTheDocument();
    expect(checkbox).toBeEnabled();
    expect(checkbox).toBeChecked();
  });

  it("gives each rendered marker hint a unique accessible association", () => {
    render(<><StartRoastForm onStart={vi.fn()} /><StartRoastForm onStart={vi.fn()} /></>);
    const checkboxes = screen.getAllByTestId("start-roast-test-run");
    expect(checkboxes[0].getAttribute("aria-describedby")).not.toBe(checkboxes[1].getAttribute("aria-describedby"));
    for (const checkbox of checkboxes) {
      expect(checkbox).toHaveAccessibleDescription("Recorded with this run; cannot be changed after start.");
    }
  });

  it("emits the current choice separately from the profile at each submit", async () => {
    const onStart = vi.fn().mockRejectedValue(new Error("try again"));
    render(<StartRoastForm onStart={onStart} />);
    fillMinimum();
    expect(screen.getByTestId("start-roast-test-run")).not.toBeChecked();
    fireEvent.click(screen.getByTestId("start-roast-test-run"));
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await screen.findByText("try again");
    expect(onStart.mock.calls[0][1]).toBe(true);
    expect(onStart.mock.calls[0][0]).not.toHaveProperty("test_run");
    fireEvent.click(screen.getByTestId("start-roast-test-run"));
    fireEvent.submit(screen.getByTestId("start-roast-form"));
    await waitFor(() => expect(onStart).toHaveBeenCalledTimes(2));
    expect(onStart.mock.calls[1][1]).toBe(false);
    expect(onStart.mock.calls[1][0]).not.toHaveProperty("test_run");
  });
});

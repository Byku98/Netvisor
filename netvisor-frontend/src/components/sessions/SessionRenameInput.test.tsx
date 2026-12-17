import { beforeEach, describe, expect, it, vi } from "vitest";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { SessionRenameInput } from "@/components/sessions/SessionRenameInput";
import { useI18n } from "@/i18n";

describe("SessionRenameInput", () => {
  beforeEach(() => {
    localStorage.clear();
    useI18n.setState({ lang: "en" });
  });

  it("renders the current name, has an aria label, and focuses the input", () => {
    render(
      <SessionRenameInput
        current="capture-1"
        onCommit={vi.fn(async () => {})}
        onDone={vi.fn()}
      />,
    );

    const input = screen.getByRole("textbox", { name: "Rename session" });
    expect(input).toHaveValue("capture-1");
    expect(input).toHaveFocus();
  });

  it("shows local validation errors without calling onCommit", () => {
    const onCommit = vi.fn(async () => {});
    render(
      <SessionRenameInput current="capture-1" onCommit={onCommit} onDone={vi.fn()} />,
    );

    const input = screen.getByRole("textbox", { name: "Rename session" });

    fireEvent.change(input, { target: { value: "   " } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(screen.getByText("Session name cannot be empty")).toBeInTheDocument();

    fireEvent.change(input, { target: { value: "a".repeat(201) } });
    fireEvent.keyDown(input, { key: "Enter" });
    expect(
      screen.getByText("Session name must be at most 200 characters"),
    ).toBeInTheDocument();

    expect(onCommit).not.toHaveBeenCalled();
  });

  it("commits a trimmed valid name on Enter and calls onDone", async () => {
    const onCommit = vi.fn(async () => {});
    const onDone = vi.fn();
    render(
      <SessionRenameInput current="capture-1" onCommit={onCommit} onDone={onDone} />,
    );

    const input = screen.getByRole("textbox", { name: "Rename session" });
    fireEvent.change(input, { target: { value: "  renamed  " } });
    fireEvent.keyDown(input, { key: "Enter" });

    await waitFor(() => expect(onDone).toHaveBeenCalledTimes(1));
    expect(onCommit).toHaveBeenCalledWith("renamed");
  });

  it("surfaces commit errors and cancels on Escape", async () => {
    const onCommit = vi.fn(async () => {
      throw new Error("Server says no");
    });
    const onDone = vi.fn();
    render(
      <SessionRenameInput current="capture-1" onCommit={onCommit} onDone={onDone} />,
    );

    const input = screen.getByRole("textbox", { name: "Rename session" });
    fireEvent.change(input, { target: { value: "renamed" } });
    fireEvent.keyDown(input, { key: "Enter" });

    expect(await screen.findByText("Server says no")).toBeInTheDocument();
    expect(input).not.toBeDisabled();

    fireEvent.keyDown(input, { key: "Escape" });
    expect(onDone).toHaveBeenCalledTimes(1);
  });
});

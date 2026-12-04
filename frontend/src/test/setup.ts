import "@testing-library/jest-dom/vitest";
import { cleanup } from "@testing-library/react";
import { afterEach } from "vitest";

afterEach(cleanup);

// jsdom has no layout, so it lacks scrollIntoView, which the chat calls on every new message
Element.prototype.scrollIntoView = () => {};

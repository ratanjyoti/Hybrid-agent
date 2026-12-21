import { describe, expect, it } from "vitest";

import { ApiError, errorMessage, toApiError, validationProblem } from "@/lib/api/client";

describe("errorMessage: a validation error says what to fix", () => {
  it("uses the field message the API now sends", () => {
    const err = toApiError(422, {
      error: {
        code: "validation_error",
        message: "Name: String should have at most 200 characters",
        details: { errors: [{ loc: ["body", "name"], msg: "String should have at most 200 characters" }] },
      },
    });
    expect(errorMessage(err)).toBe("Name: String should have at most 200 characters");
  });

  it("builds the message from the first problem when the server sent only a generic one", () => {
    const git = toApiError(422, {
      error: {
        code: "validation_error",
        message: "The request is not valid",
        details: {
          errors: [{ loc: ["body", "source", "git", "url"], msg: "Value error, Use an https git URL without credentials" }],
        },
      },
    });
    expect(errorMessage(git)).toBe("URL: Use an https git URL without credentials");

    const rate = toApiError(422, {
      error: {
        code: "validation_error",
        message: "The request is not valid",
        details: { errors: [{ loc: ["body", "defaults", "review_sample_rate"], msg: "Input should be less than or equal to 1" }] },
      },
    });
    expect(errorMessage(rate)).toBe("Review sample rate: Input should be less than or equal to 1");

    // FastAPI's own format, without the app's error envelope.
    const raw = toApiError(422, { detail: [{ loc: ["body", "text"], msg: "String should have at most 20000 characters" }] });
    expect(errorMessage(raw)).toBe("Message: String should have at most 20000 characters");
  });

  it("keeps other errors and a validation error without details as they are", () => {
    expect(errorMessage(new ApiError(400, "upload_again", "Upload the zip again to retry"))).toBe("Upload the zip again to retry");
    expect(errorMessage(new ApiError(422, "validation_error", "The request is not valid"))).toBe("The request is not valid");
    expect(validationProblem({ errors: [{ loc: ["body"], msg: "field required" }] })).toBe("Field required");
    expect(validationProblem({ errors: [] })).toBeNull();
  });
});

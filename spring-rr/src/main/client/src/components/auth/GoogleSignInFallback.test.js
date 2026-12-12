import React from "react";
import {render, screen} from "@testing-library/react";
import LoginForm from "./LoginForm";
import SignupForm from "./SignupForm";
import WelcomePage from "../pages/WelcomePage";

jest.mock("../../util/hooks/UseMyRecaptcha", () => ({useMyRecaptcha: () => ({needsCaptcha: false})}));
jest.mock("@reach/router", () => ({
    ...jest.requireActual("@reach/router"),
    useNavigate: () => jest.fn()
}));

test.each([LoginForm, SignupForm, WelcomePage])(
    "%p offers an accessible text Google sign-in link without a logo",
    Component => {
        const previous = process.env.REACT_APP_GOOGLE_LOGIN_ENABLED;
        process.env.REACT_APP_GOOGLE_LOGIN_ENABLED = "true";
        window.history.replaceState({}, "", "/welcome");
        try {
            const {container} = render(<Component/>);
            expect(screen.getByRole("link", {name: "Continue with Google"}))
                .toHaveAttribute("href", "/oauth2/authorization/google");
            expect(container.querySelector("img")).toBeNull();
        } finally {
            if (previous === undefined) {
                delete process.env.REACT_APP_GOOGLE_LOGIN_ENABLED;
            } else {
                process.env.REACT_APP_GOOGLE_LOGIN_ENABLED = previous;
            }
        }
    }
);

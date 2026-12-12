import React from "react";
import {fireEvent, render, screen, waitFor} from "@testing-library/react";
import EmailVerificationAlert from "./EmailVerificationAlert";
import {MyToastContext} from "../../util/context/MyToastContext";
import {HttpContext} from "../../util/hooks/useHttp";

function renderAlert(type) {
    const sendRequest = jest.fn().mockResolvedValue({success: true});
    const addToast = jest.fn();
    const view = render(
        <HttpContext.Provider value={{sendRequest}}>
            <MyToastContext.Provider value={{addToast}}>
                <EmailVerificationAlert type={type}/>
            </MyToastContext.Provider>
        </HttpContext.Provider>
    );
    return {...view, sendRequest, addToast};
}

test("verification instructions do not invent a sender address", () => {
    const {container} = renderAlert(1);
    expect(screen.getByText(/check your spam folder/i)).toBeInTheDocument();
    expect(container).not.toHaveTextContent(/@|email will be from/i);
});

test("resending still uses the confirmation endpoint", async () => {
    const {sendRequest, addToast} = renderAlert(1);
    fireEvent.click(screen.getByText(/click here and we'll send it again/i));
    expect(sendRequest).toHaveBeenCalledWith("/api/sendConfirmation/", {method: "PUT"});
    await waitFor(() => expect(addToast).toHaveBeenCalledWith("Email sent", "SUCCESS"));
});

test("missing-email instructions remain available", () => {
    renderAlert(2);
    expect(screen.getByText(/you need to enter an email and verify it/i)).toBeInTheDocument();
});

import React from "react";
import SignupForm from "./SignupForm";

export default function PasswordReset(props) {
    let resetCode = props.resetCode
    return (
        <SignupForm resetCode={resetCode} isPasswordReset={true}/>
    )
}
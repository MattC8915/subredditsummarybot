import Alert from "react-bootstrap/Alert";
import React, {useContext} from "react";
import {ERROR_TOAST, SUCCESS_TOAST} from "../../util/Util";
import {MyToastContext} from "../../util/context/MyToastContext";
import {HttpContext} from "../../util/hooks/useHttp";

export default function EmailVerificationAlert(props) {
    let toastContext = useContext(MyToastContext);
    let httpContext = useContext(HttpContext);

    function sendConfirmationEmail() {
        let options = {
            method: "PUT",
        }
        httpContext.sendRequest("/api/sendConfirmation/", options).then((resp) => {
            if (resp && resp.success) {
                toastContext.addToast("Email sent", SUCCESS_TOAST);
            }
        }).catch((resp) => {
            if (resp && resp.error && resp.error === "too-many") {
                toastContext.addToast("You are doing that too often. Wait a few minutes and try again.", ERROR_TOAST);
            } else {
                toastContext.addToast("Error sending email.", ERROR_TOAST);
            }
        })
    }

    return (
        <Alert variant={"warning"} style={{marginTop: "10px"}}>
            <Alert.Heading>Email verification required</Alert.Heading>
            {props.type === 1 ? (
                <div>
                    <p>Check your email for a verification link.</p>
                    <p>You won't receive any email roundups until you verify. </p>
                    <p>If you didn't receive an email
                        <Alert.Link onClick={() => sendConfirmationEmail()}>
                            &nbsp;click here and we'll send it again.</Alert.Link>
                    </p>
                    <p>If the verification email hasn't arrived, make sure to check your spam folder.</p>
                </div>
            ) : (
                <div>
                    <p>You need to enter an email and verify it before you can receive email roundups.
                        Alternatively you can switch to reddit message notifications.</p>
                </div>
            )}
        </Alert>
    )
}
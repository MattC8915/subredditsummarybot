import React, {useContext, useState} from "react";
import Card from "react-bootstrap/Card";
import Form from "react-bootstrap/Form";
import Button from "react-bootstrap/Button";
import {MyToastContext} from "../../util/context/MyToastContext";
import {ERROR_TOAST, SUCCESS_TOAST, WARNING_TOAST} from "../../util/Util";
import {useNavigate} from "@reach/router";
import {HttpContext} from "../../util/hooks/useHttp";

export default function ForgotPassword(props) {
    let nav = useNavigate();
    let httpContext = useContext(HttpContext);

    let [username, setUsername] = useState("");
    let [sendEmail, setSendEmail] = useState(false);
    let toastContext = useContext(MyToastContext);

    function submitUsername() {
        if (username.trim() === "") {
            toastContext.addToast("Enter a username.", ERROR_TOAST);
            return;
        }
        let opts = {
            method: "POST",
            body: JSON.stringify({"username": username, "deliveryMethod": sendEmail ? "EMAIL" : "REDDIT"})
        }
        httpContext.sendRequest("/forgotPassword", opts).then((resp) => {
            if (resp && resp.success) {
                let replyType = resp.replyType === "email" ? "email" : "reddit account";
                toastContext.addToast(`A password reset link was sent to your ${replyType}`, SUCCESS_TOAST)
                nav("/welcome")
            }
        }).catch((resp) => {
            if (resp && resp.error) {
                switch (resp.error) {
                    case "no-contact":
                        toastContext.addToast("Your account doesn't have any contact methods configured so your " +
                            "password cannot be reset", WARNING_TOAST);
                        break
                    case "not-managed":
                        toastContext.addToast("Your account password is not managed by Roundup for Reddit. " +
                            "You need to login with your facebook or google credentials", WARNING_TOAST);
                        break;
                    // case "no-verified-email":
                    //     toastContext.addToast("Your account doesn't have a verified email address.", ERROR_TOAST);
                    //     break;
                    // case "no-reddit":
                    //     toastContext.addToast("Your account doesn't have an connected reddit account.", ERROR_TOAST);
                    //     break;
                    // case "no-account":
                    //     toastContext.addToast("An account with that username was not found", ERROR_TOAST);
                    //     break;
                    default:
                        toastContext.addToast("Error sending password reset link.", ERROR_TOAST)
                        break;
                }
            }
        })
    }

    function onDeliverMethodRadioChange(event) {
        if (event.target.id === "sendEmail") {
            setSendEmail(true);
        } else if (event.target.id === "sendReddit") {
            setSendEmail(false);
        }
    }

    return (
        <Card>
            <Card.Header>Send Password Reset Link</Card.Header>
            <Card.Body>
                <Form>
                    <Form.Label>Enter Roundup for Reddit username:</Form.Label>
                    <Form.Control value={username}
                                  autoComplete={"username"}
                        // id={"username-forgot"}
                                  onChange={(e) => setUsername(e.target.value)}/>
                    <Form.Label>Send link to:</Form.Label>
                    <br/>
                    <Form.Check id={"sendEmail"}
                                disabled
                                checked={sendEmail}
                                type={"radio"}
                                name={"sendEmail"}
                                onChange={onDeliverMethodRadioChange}
                                label={"Email"}
                                inline
                    />
                    <Form.Check id={"sendReddit"}
                                checked={!sendEmail}
                                type={"radio"}
                                name={"sendReddit"}
                                onChange={onDeliverMethodRadioChange}
                                label={"Reddit account"}
                                inline
                    />

                    <br/>
                    <Button style={{marginTop: "10px", marginRight: '15px'}}
                            onClick={submitUsername}>
                        Submit
                    </Button>

                    <Button style={{marginTop: "10px"}}
                            variant="secondary" onClick={() => {
                        nav("/welcome/login")
                    }}>
                        Cancel
                    </Button>
                </Form>
            </Card.Body>
        </Card>
    )
}
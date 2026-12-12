import React, {useCallback, useContext, useMemo} from "react";
import Card from "react-bootstrap/Card";
import Anchor from "../Anchor";
import Button from "react-bootstrap/Button";
import {HttpContext} from "../../util/hooks/useHttp";
import {MyToastContext} from "../../util/context/MyToastContext";
import {ERROR_TOAST, logger, SUCCESS_TOAST, WARNING_TOAST} from "../../util/Util";
import {useStateWithSessionStorage} from "../../util/hooks/useSessionStorage";
import {useMyRecaptcha} from "../../util/hooks/UseMyRecaptcha";

export default function AboutPage(props) {
    let httpContext = useContext(HttpContext);
    let toastContext = useContext(MyToastContext);
    let [numMessages, setNumMessages] = useStateWithSessionStorage("_num_messages", 0)
    let [message, setMessage] = useStateWithSessionStorage("_userfeedback", "")

    let {needsCaptcha, solvedCaptcha, setNeedsCaptcha, captchaDomObject} = useMyRecaptcha()

    let sendFeedback = useCallback(() => {
        if (needsCaptcha && !solvedCaptcha) {
            toastContext.addToast("Please solve the captcha", WARNING_TOAST);
             return;
        }
        if (numMessages > 0 && !solvedCaptcha) {
            setNeedsCaptcha(true)
            return
        }
        if (!message) {
            toastContext.addToast("Enter a message", WARNING_TOAST)
            return
        }
        let options = {
            method: "POST",
            body: message
        }
        httpContext.sendRequest("/api/feedback", options)
        .then((resp) => {
            toastContext.addToast("Message sent", SUCCESS_TOAST);
            setMessage("")
            setNumMessages(numMessages + 1)
            logger("feedback response", resp)
        }).catch((resp) => {
            logger("feedback catch", resp)
            setNeedsCaptcha(true)
            toastContext.addToast("There was an error sending feedback.", ERROR_TOAST);
        })

    }, [message, httpContext, numMessages, needsCaptcha, solvedCaptcha, setMessage, setNeedsCaptcha, setNumMessages, toastContext])

    let captchaDom = useMemo(() => {
        return captchaDomObject
    }, [captchaDomObject])

    return (
        <div className={"centerDiv"}>
            <Card>
                <Card.Header>
                    <Card.Title>Feedback</Card.Title>
                </Card.Header>
                <Card.Body>
                    <p>
                        Send feedback to the operator of this installation:
                    </p>
                    <p>
                        (Note: If you want a response, make sure you have configured an email or reddit account on
                        <Anchor className={"reg-link"} href={"/profile"}> the profile page </Anchor> before sending a message.)
                    </p>
                    <textarea style={{width: "75%", height: "10rem"}} value={message} onChange={(val, v2) => {
                        setMessage(val.currentTarget.value)
                    }}></textarea>
                    <br/>
                    <Button type={"variant"} onClick={sendFeedback}>
                        Enter
                    </Button>
                    <br/>

                </Card.Body>
            </Card>

            {needsCaptcha && !solvedCaptcha &&
                captchaDom
            }
            {/*<br/>*/}
            {/*<Card>*/}
            {/*    <Card.Header>*/}
            {/*        <Card.Title>About</Card.Title>*/}
            {/*    </Card.Header>*/}
            {/*    <Card.Body>*/}
            {/*        <p>*/}
            {/*            This site was built and is maintained by one person mostly for practice and as something*/}
            {/*            to add to my resume. It started out as just a reddit bot, which I created so I could keep*/}
            {/*            up with new music without needing to browse reddit every day.*/}
            {/*            /!*If you would like to donate to help with server costs you can do so here*!/*/}
            {/*            /!*(TODO insert paypal link, bitcoin address ...)*!/*/}
            {/*        </p>*/}
            {/*    </Card.Body>*/}
            {/*</Card>*/}
        </div>
    )
}
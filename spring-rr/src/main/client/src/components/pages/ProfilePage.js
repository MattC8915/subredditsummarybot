import {VerifiedAccountsContext} from "../../util/context/VerifiedAccountsContext";
import {
    ERROR_TOAST, getCryptoSecureRandom,
    INFO_TOAST,
    REDDIT_AUTH_URL, SUCCESS_TOAST
} from "../../util/Util";
import Form from "react-bootstrap/Form";
import Button from "react-bootstrap/cjs/Button";
import {MyToastContext} from "../../util/context/MyToastContext";
import Alert from "react-bootstrap/Alert";
import Card from "react-bootstrap/cjs/Card";
import Modal from "react-bootstrap/Modal";
import {HttpContext} from "../../util/hooks/useHttp";
import RedditButton from "../RedditButton";
import useResetScroll from "../../util/hooks/useResetScroll";
import Anchor from "../Anchor";
import EmailVerificationAlert from "../auth/EmailVerificationAlert";
import {SpotifyContext} from "../media_queue/spotify/SpotifyConnect";
import React, {useCallback, useContext, useMemo, useState} from "react";
import {SubredditConfigContext} from "../../util/context/SubredditConfigContext";
import {useStateWithSessionStorage} from "../../util/hooks/useSessionStorage";
import Container from "react-bootstrap/Container";

let emailValidator = require("email-validator");

export default function ProfilePage(props) {
    useResetScroll()
    let httpContext = useContext(HttpContext);
    let verifiedAccountsContext = useContext(VerifiedAccountsContext);
    let configContext = useContext(SubredditConfigContext);
    let toastContext = useContext(MyToastContext);
    let redditAccount = verifiedAccountsContext.reddit;
    let [savedEmail, setSavedEmail] = useState(verifiedAccountsContext.email);
    let {spotifyUsername} = verifiedAccountsContext.spotifyAuth;
    let {spotifyConnect} = useContext(SpotifyContext);

    let deliveryMethod = useMemo(() => {
        return verifiedAccountsContext?.delivery?.toLowerCase()
    }, [verifiedAccountsContext])

    let [tempEmail, setTempEmail] = useStateWithSessionStorage("tempEmail", "");
    let [editingEmail, setEditingEmail] = useStateWithSessionStorage("editingEmail", false);
    let [showDeleteAccountModal, setShowDeleteAccountModal] = useState(false);
    let [showChangePassword, setShowChangePassword] = useState(false);
    let [currentPassword, setCurrentPassword] = useState("");
    let [newPassword, setNewPassword] = useState("");
    let [newPasswordConfirm, setNewPasswordConfirm] = useState("");


    let saveEmail = useCallback(() => {
        tempEmail = tempEmail.trim();
        let isValid = emailValidator.validate(tempEmail);
        if (!isValid) {
            toastContext.addToast("Invalid email address", ERROR_TOAST);
        } else {
            let prevEmail = savedEmail && savedEmail.username ? savedEmail.username.toLowerCase() : "";
            if ((tempEmail.toLowerCase() !== prevEmail) || !savedEmail) {
                setSavedEmail({"username": "saving email...", "verified": false})
                setEditingEmail(false);
                let options = {
                    method: "PUT",
                    body: JSON.stringify({email: tempEmail})
                }
                httpContext.sendRequest("/api/email/", options).then((resp) => {
                    if (resp && resp.success) {
                        toastContext.addToast("Successfully saved your email.", SUCCESS_TOAST);
                        setEditingEmail(false);
                        verifiedAccountsContext.loadUserData(true);
                    }
                }).catch((resp) => {
                    setSavedEmail(savedEmail)
                    // TODO add a utility method that looks for error responses and emits the correct toast
                    //  (Not just for here, for all catch clauses)
                    if (resp && resp.error && resp.error === "invalid-email") {
                        toastContext.addToast("Error sending confirmation email. " +
                            "Are you sure you entered a valid email?", ERROR_TOAST);
                    } else if (resp && resp.error && resp.error === "used-email") {
                        toastContext.addToast("Another account is already using this email address", ERROR_TOAST);
                    } else {
                        toastContext.addToast("There was an error saving your email", ERROR_TOAST);
                    }
                })
            } else {
                toastContext.addToast("No changes made", INFO_TOAST);
                setEditingEmail(false);
            }
        }

    }, [savedEmail, tempEmail, setTempEmail, setEditingEmail])


    function handleDeleteModalClose(event) {
        if (event.target.id === "modal-delete") {
            let opts = {
                method: "POST"
            }
            httpContext.sendRequest("/deleteAccount", opts)
                .then((resp) => {
                    if (resp && resp.success) {
                        toastContext.addToast("Account deleted", SUCCESS_TOAST);
                        window.location.pathname = "/welcome"
                    }
                })
                .catch(() => {
                    toastContext.addToast("There was an error deleting your account. " +
                        "Please try again.", ERROR_TOAST);
                })
        } else {
            setShowDeleteAccountModal(false)
        }
    }

    function changePassword() {
        if (newPassword.length < 8) {
            toastContext.addToast("Password must be at least 8 characters", ERROR_TOAST);
        } else if (newPassword !== newPasswordConfirm) {
            toastContext.addToast("Your new passwords do not match", ERROR_TOAST);
        } else {
            let opts = {
                method: "POST",
                body: JSON.stringify({"newPassword": newPassword, "oldPassword": currentPassword})
            }
            httpContext.sendRequest("/password", opts)
                .then((resp) => {
                    if (resp && resp.success) {
                        toastContext.addToast("Successfully changed password", SUCCESS_TOAST);
                        setShowChangePassword(false);
                    }
                })
                .catch((resp) => {
                    if (resp && resp.error && resp.error === "password-small") {
                        toastContext.addToast("Password must be at least 8 characters", ERROR_TOAST);
                    } else if (resp && resp.error && resp.error === "password-large") {
                        toastContext.addToast("Password must be less than 100 characters", ERROR_TOAST);
                    } else if (resp && resp.error && resp.error === "password-incorrect") {
                        toastContext.addToast("Current password is incorrect", ERROR_TOAST);
                    } else {
                        toastContext.addToast("There was an error changing your password", ERROR_TOAST);
                    }
                })
        }
    }

    function goToRedditAuthUrl() {
        // TODO this function is duplicated in AddSubreddit.js
        // create a random state variable
        let state = getCryptoSecureRandom();

        // send the state to the server
        let options = {method: "PUT"}
        httpContext.sendRequest(`/state/${state}`, options)
            .then((resp) => {
                if (resp && resp.success) {
                    // go to the reddit auth url
                    let url = REDDIT_AUTH_URL;
                    url += `&state=${state}`
                    window.location.href = url
                } else {
                    toastContext.addToast("Error authenticating with reddit at this time. Please try again later.", ERROR_TOAST)
                }
            })
            .catch((resp) => {
                toastContext.addToast("Error authenticating with reddit at this time. Please try again later.", ERROR_TOAST)
            })
    }

    function initiateRedditTest() {
        httpContext.sendRequest("/redditTest", "PUT")
            .then((redditAcct) => {
                redditAcct.subscribedTo = null;
                if (!redditAcct.messageError) {
                    toastContext.addToast("It worked!", SUCCESS_TOAST)
                } else {
                    toastContext.addToast("I am still unable to send you a message", ERROR_TOAST)
                }
                verifiedAccountsContext.setRedditAccount(redditAcct);
            })
            .catch((resp) => {
                toastContext.addToast("Unknown error occurred, please try again.", ERROR_TOAST)
            })
    }

    function getRedditError(error_type) {
        let errHeader = "";
        let errMsg = "";

        if (error_type === "INVALID_USER") {
            errHeader = "This account is suspended (I think)";
            errMsg = <p>I am unable to message suspended accounts, please connect a different reddit account.</p>
        } else if (error_type === "NOT_WHITELISTED_BY_USER_MESSAGE") {
            errHeader = "Your account has restrictions on who can send you messages."
            errMsg = (
                <div>
                    <p>I cannot send a messages to this reddit account until the bot is whitelisted.
                        Add this deployment's bot account&nbsp;
                        <Anchor href='https://new.reddit.com/settings/messaging'>
                            to your whitelist here.
                        </Anchor>
                    </p>
                    <p>Once you have done this, come back here and click the following button
                        so you can verify that it worked.</p>
                    <Button variant={"secondary"} onClick={initiateRedditTest}>Click Here</Button>
                </div>
            )
        } else {
            return <div/>
        }
        return (
            <div>
                <Alert variant={"danger"}>
                    <Alert.Heading>{errHeader}</Alert.Heading>
                    {errMsg}
                </Alert>
            </div>
        )
    }

    function saveNotificationType(type) {
        let options = {
            method: "PUT",
            body: JSON.stringify({email: tempEmail})
        }
        verifiedAccountsContext.setDelivery(type)
        httpContext.sendRequest("/api/notifs/" + type, options).then((resp) => {
            if (resp && resp.success) {
                toastContext.addToast("Saved notification method", SUCCESS_TOAST);
                verifiedAccountsContext.loadUserData(true);
                configContext.loadConfigData(true);
            }
        }).catch(()=> {
            toastContext.addToast("Error saving notification method", ERROR_TOAST);
        })
    }

    return (
        <div className={"centerDiv profilePage"}>
            {/* Delete account modal */}
            <Modal show={showDeleteAccountModal} centered={true} onHide={handleDeleteModalClose}>
                <Modal.Title>⚠️ Confirm Delete</Modal.Title>
                <Modal.Body>
                    <p>
                        Are you sure you want to delete your account? You will no longer receive any roundups. This
                        cannot be undone.
                    </p>
                </Modal.Body>
                <Modal.Footer>
                    <Button id={"modal-cancel"} variant={"secondary"} onClick={handleDeleteModalClose}>Cancel</Button>
                    <Button id={"modal-delete"} variant={"danger"} onClick={handleDeleteModalClose}>Delete</Button>
                </Modal.Footer>
            </Modal>

            <Card className={"top_level_card"}>
                <Card.Header>
                    <h4>Accounts</h4>
                </Card.Header>
                <Card.Body>
                    {verifiedAccountsContext.displayName && (
                        <Form.Group>
                            <Form.Label >
                                <h4 style={{display: "inline"}}>R4R Username:</h4>&nbsp;
                                <b>{verifiedAccountsContext.displayName}</b>
                            </Form.Label>

                            <br/>
                            <br/>
                            {verifiedAccountsContext.entityProvider === "REDDIT_ROUNDUP" ? (
                                <>
                                {showChangePassword ? (
                                    <Form>
                                        {/*current password*/}
                                        <Form.Label>Enter current password</Form.Label>
                                        <Form.Control type={"password"} value={currentPassword}
                                                      autoComplete={"current-password"}
                                                      onChange={(e) => setCurrentPassword(e.target.value)}/>

                                        {/*new password*/}
                                        <Form.Label>Enter new password</Form.Label>
                                        <Form.Control type={"password"} value={newPassword} autoComplete={"new-password"}
                                                      onChange={(e) => setNewPassword(e.target.value)}/>

                                        {/*confirm new password*/}
                                        <Form.Label>Confirm new password</Form.Label>
                                        <Form.Control type={"password"} value={newPasswordConfirm}
                                                      autoComplete={"new-password"}
                                                      onChange={(e) => setNewPasswordConfirm(e.target.value)}/>

                                        <Button style={{marginTop: "10px"}} onClick={changePassword}>
                                            Change Password
                                        </Button>
                                        &nbsp;
                                        <Button variant={"secondary"} style={{marginTop: "10px"}} onClick={() => setShowChangePassword(false)}>
                                            Cancel
                                        </Button>
                                    </Form>
                                ) : (
                                    <Button variant={"primary"}
                                        onClick={() => setShowChangePassword(true)}>
                                        Change your password
                                    </Button>
                                )}
                                </>
                            ) : (
                                <>
                                    (Signed in with {verifiedAccountsContext.entityProvider.toLowerCase()})
                                </>
                            )}

                        </Form.Group>
                    )}

                    <Form.Group>
                        <Form.Label>
                            <h4>Notification method:</h4>&nbsp;
                        </Form.Label>
                        <br/>
                        <Form.Check type={"radio"}
                                    name={"notifEmail"}
                                    inline
                                    label={"Email"}
                                    id={"notif-email"}
                                    checked={deliveryMethod.toLowerCase() === "email"}
                                    onChange={() => {
                                        saveNotificationType("email")
                                    }}/>
                        <br/>

                        <Form.Check type={"radio"}
                                    name={"notifReddit"}
                                    inline
                                    label={"Reddit messages"}
                                    id={"notif-reddit"}
                                    checked={deliveryMethod.toLowerCase() === "reddit"}
                                    onChange={() => {
                                        saveNotificationType("reddit")
                                    }}/>
                    </Form.Group>

                    {redditAccount ? (
                        <Form.Group>
                            {/*<Image height={30} width={30} src={reddit_img}/>*/}
                                <Form.Label>
                                    <h4 style={{display: "inline"}}>Reddit Username:</h4>
                                </Form.Label>
                            &nbsp;
                                <b>{redditAccount.username}</b>
                                <br/>
                                <br/>
                                {/*<Button variant={"primary"} onClick={goToRedditAuthUrl}>Switch reddit accounts</Button>*/}
                                <RedditButton text={"Switch reddit accounts"} clickFunction={goToRedditAuthUrl}/>
                                {redditAccount.messageError && (
                                    getRedditError(redditAccount.messageError)
                                )}
                        </Form.Group>
                    ) : (
                        <Form.Group>
                            <Form.Label>
                                <h4>Reddit:</h4>
                            </Form.Label>
                            <br/>
                            <RedditButton text={"Connect a reddit account"} clickFunction={goToRedditAuthUrl}/>

                            {configContext.redditError &&
                                <Alert variant={"warning"} style={{marginTop: "10px"}}>
                                    <Alert.Heading>Reddit account required</Alert.Heading>
                                    <p>You need to connect a reddit account before you can receive roundups through
                                        reddit. Alternatively you can switch to email notifications.
                                    </p>
                                </Alert>
                            }
                        </Form.Group>
                    )}

                    {savedEmail && !editingEmail ? (
                        // if an email acct exists and it's not currently being edited
                        <Form.Group>
                            <Form.Label>
                                <h4>Email:</h4>
                            </Form.Label>&nbsp;
                            <b>{savedEmail.username}</b>
                            <br/>
                            <Button onClick={() => {
                                setEditingEmail(true);
                                setTempEmail(savedEmail.username);
                            }}>Edit</Button>
                            {savedEmail.isVerified === false && (
                                <EmailVerificationAlert type={1}/>
                            )}
                        </Form.Group>
                    ) : (
                        // if an email acct doesn't exist, or it's being edited right now
                        <Form.Group>
                            <Form.Label><h4>Email:</h4></Form.Label>&nbsp;
                            <Form.Control type={"email"} value={tempEmail} name={"email"} onChange={(v) => {
                                setTempEmail(v.target.value)
                            }}/>
                            <Button onClick={saveEmail} style={{marginTop: "10px"}}>
                                Save
                            </Button>&nbsp;&nbsp;
                            <Button variant={"secondary"} onClick={() => {
                                setEditingEmail(false)
                                setTempEmail("")
                            }} style={{marginTop: "10px"}}>
                                Cancel
                            </Button>
                            {configContext.emailError && (
                                <EmailVerificationAlert type={2}/>
                            )}
                        </Form.Group>
                    )}
                        <Form.Group>
                            <h4 style={{display: "inline"}}>Spotify Account: </h4>
                        {spotifyUsername
                            ? (
                                <>
                                    <b>{spotifyUsername}</b>
                                    <br/>
                                    <br/>
                                    <Button variant={"primary"} onClick={spotifyConnect.api.goToSpotifyAuthUrl}>
                                        Switch Spotify Account
                                    </Button>
                                </>
                            ) : (
                                <>
                                    <br/>
                                    <Button variant={"primary"} onClick={spotifyConnect.api.goToSpotifyAuthUrl}>
                                        Connect Spotify Account
                                    </Button>
                                </>
                            )
                        }
                        </Form.Group>
                    {/*</Form>*/}
                </Card.Body>
            </Card>


            <Card style={{marginTop: "10px"}} className={"top_level_card"}>
                <Card.Header><h4>Delete Account</h4></Card.Header>
                <Card.Body>
                    <Button style={{border: "2px solid black"}} variant={"danger"}
                            onClick={() => setShowDeleteAccountModal(true)}>
                        Click here to delete your account
                    </Button>
                </Card.Body>
            </Card>

            <Container>
                <Anchor href={"/privacy"}>Privacy Policy</Anchor>
                &nbsp;
                &nbsp;
                &nbsp;
                <Anchor href={"/terms"}>Terms of Service</Anchor>
            </Container>
        </div>
    );
}
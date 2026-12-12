import React, {useCallback, useContext, useReducer, useRef, useState} from "react";
import {FaPlusSquare} from 'react-icons/fa'
import {TbArrowBack} from 'react-icons/tb'
import Button from "react-bootstrap/Button";
import ConfigSection from "./ConfigSection";
import Form from "react-bootstrap/Form";
import {
    createSubredditConfigObject,
    days_of_week,
    DELIVER_BY_EMAIL,
    DELIVER_BY_REDDIT,
    ERROR_TOAST,
    getdefaultSectionObject, getImagesSection,
    getRandomItem, getStreamingSection, getVideoSection,
    SUCCESS_TOAST, TIME_VALUES
} from "../../util/Util";
import {
    ADD_CONFIG_SECTION_ACTION, ADD_FILTER_ACTION, configReducer,
    ConfigSectionsContext,
    DELETE_CONFIG_SECTION_ACTION, DELETE_FILTER_ACTION, EDIT_CONFIG_NAME_ACTION,
    EDIT_CONFIG_SECTION_ACTION, EDIT_FILTER_ACTION
} from "../../util/context/ConfigSectionsContext";
import Col from "react-bootstrap/Col";
import Row from "react-bootstrap/Row";
import Container from "react-bootstrap/Container";
import {useNavigate} from "@reach/router";
import {SubredditConfigContext} from "../../util/context/SubredditConfigContext";
import useResetScroll from "../../util/hooks/useResetScroll";
import Modal from "react-bootstrap/Modal";
import {MyToastContext} from "../../util/context/MyToastContext";
import {HttpContext} from "../../util/hooks/useHttp";
import Loading from "../Loading";
import Anchor from "../Anchor";
import {GaContext} from "../../App";


export default function EditConfig(props) {
    // TODO make filters draggable
    //  https://github.com/STRML/react-draggable
    //  https://github.com/knadh/dragmove.js
    //  https://github.com/STRML/react-grid-layout
    useResetScroll();
    let httpContext = useContext(HttpContext);
    let subConfigContext = useContext(SubredditConfigContext);
    let toastContext = useContext(MyToastContext);
    let {gaTrack, logger} = useContext(GaContext)

    let nav = useNavigate();
    let selectDayRef = useRef();

    let [isSaving, setIsSaving] = useState(false);
    let [showUnsavedChangesModal, setShowUnsavedChangesModal] = useState(false);
    let [showDeleteModal, setShowDeleteModal] = useState(false);

    // this object is populated with the useNavigate function from reach router
    let config = props.location.state.config;
    if (Array.isArray(config)) {
        config = config[0];
    }
    let subreddit = config.subreddit;
    let [configSections, configSectionsDispatch] = useReducer(configReducer, config.configSections);

    let dispatchShim = useCallback((data) => {
        gaTrack("config_reducer " + data.type, data.payload)
        configSectionsDispatch(data)
    }, [gaTrack, configSectionsDispatch])

    let [deliveryMethod, setDeliveryMethod] = useState(config.deliveryMethod);
    let [mailTime, setMailTime] = useState(config.mailTime);
    // noinspection JSIncompatibleTypesComparison
    let [mailDaily, setMailDaily] = useState(config.mailDay === "daily" || config.daily === true);
    let [dayToMail, setDayToMail] = useState(config.mailDay);

    function deleteSection(id) {
        dispatchShim({type: DELETE_CONFIG_SECTION_ACTION, payload: id});
    }

    function editExistingSection(sectionObj) {
        dispatchShim({type: EDIT_CONFIG_SECTION_ACTION, payload: sectionObj})
    }

    function editSectionName(sectionObj) {
        dispatchShim({type: EDIT_CONFIG_NAME_ACTION, payload: sectionObj})
    }

    function addDefaultSectionObject() {
        let newSection = getdefaultSectionObject();
        newSection.isEditable = true;
        newSection.isDefaultName = true;
        newSection.displayName = ""
        addNewSectionObject(newSection);
    }

    function addNewSectionObject(obj) {
        dispatchShim({type: ADD_CONFIG_SECTION_ACTION, payload: obj});
    }

    function addFilter(filterObj, parentId, sectionId) {
        dispatchShim({type: ADD_FILTER_ACTION, payload: filterObj, parentId: parentId, sectionId: sectionId})
    }

    function deleteFilter(filterId, sectionId) {
        dispatchShim({type: DELETE_FILTER_ACTION, payload: filterId, sectionId: sectionId})
    }

    function editFilter(filterObject) {
        dispatchShim({type: EDIT_FILTER_ACTION, payload: filterObject})
    }

    function subredditConfigRadioChange(arg) {
        switch (arg.currentTarget.id) {
            case "deliver-reddit-radio":
                setDeliveryMethod(DELIVER_BY_REDDIT);
                break;
            case "deliver-email-radio":
                setDeliveryMethod(DELIVER_BY_EMAIL);
                break;
            case "weekly-radio":
                setMailDaily(false);
                setDayToMail(config.mailDay ? config.mailDay : getRandomItem(days_of_week));
                break;
            case "daily-radio":
                setMailDaily(true);
                setDayToMail("daily")
                break;
            default:
                break;
        }
    }

    function handleDeleteConfigModalClose(resp) {
        // TODO this function is duplicated, search for handleDeleteConfigModalClose
        if (resp && resp.target.id === "modal-delete") {
            if (!config.id) {
                let sameSub = subConfigContext.subreddits.find((contextSub) => {
                    return contextSub.subreddit === config.subreddit;
                })
                if (sameSub) {
                    config.id = sameSub.id;
                }
            }
            if (config.id) {
                httpContext.sendRequest("/api/userconfig/" + config.id, "DELETE")
                    .then((resp) => {
                        if (resp && resp.success) {
                            let configId = resp.success;
                            subConfigContext.deleteConfig(configId, config);
                            nav("/");
                            toastContext.addToast("Successfully deleted configuration for " + config.subreddit, SUCCESS_TOAST);
                        } else {
                            toastContext.addToast("There was an error deleting your configuration. Try refreshing the page.", ERROR_TOAST);
                        }
                    })
                    .catch((resp) => {
                        toastContext.addToast("There was an error deleting your configuration. Try refreshing the page.", ERROR_TOAST);
                    });
            } else {
                toastContext.addToast("Successfully deleted config", SUCCESS_TOAST);
                nav("/");
            }
        }
        setShowDeleteModal(false);
    }

    function handleSaveModalClose(resp) {
        setShowUnsavedChangesModal(false);
    }

    function findUnsavedSection() {
        let foundOne = configSections.find((section) => {
            return section.isEditable;
        });
        return foundOne !== undefined && foundOne !== null;
    }

    function saveCallbackNoNav(reqResp, config, shouldNavHome) {
        setIsSaving(false);
        if (reqResp && reqResp.success) {
            let was_successful = reqResp.success.find(r => config.subreddit.toLowerCase() === r.toLowerCase())
            if (!was_successful) {
                toastContext.addToast("Error saving config for " + config.subreddit
                    + ". Make sure you spelled the subreddit correctly", ERROR_TOAST);
                return
            }
            configSections.forEach(conf => {
                conf.isEditable = false;
            })
            toastContext.addToast("Your configuration was saved", SUCCESS_TOAST);
            subConfigContext.setConfig(config).then((resp) => {
                gaTrack("editConfig", {config})
                if (shouldNavHome) {
                    nav("/")
                } else {
                    nav("/editConfig", {state: {config: config, scrolled: true}})
                }
            }).catch(() => {
                nav("/editConfig", {state: {config: config, scrolled: true}})
            });
        }
    }


    function saveSubredditConfig(fromChild, shouldNavAfter) {
        /**
         * Saves the new json config to the server
         * :param: fromChild - true if this function is getting called from a child ConfigSection
         */
        let unsavedChanges = findUnsavedSection();
        if (unsavedChanges && !fromChild) {
            setShowUnsavedChangesModal(true);
        } else if (("" + mailTime).trim() === "" || mailTime === undefined || mailTime === null) {
            toastContext.addToast("Please enter a value for Mail Time.", ERROR_TOAST);
        } else {
            let configObj = createSubredditConfigObject(subreddit, configSections, deliveryMethod, mailDaily,
                mailTime, dayToMail)
            configObj.id = config.id;
            let options = {
                method: "PUT",
                body: JSON.stringify(configObj),
                callback:  (resp) => {
                    saveCallbackNoNav(resp, configObj, shouldNavAfter)
                },
                errorCallback: (resp) => {
                    setIsSaving(false);
                    toastContext.addToast("There was an error saving your configuration.", ERROR_TOAST);
                }
            }
            setIsSaving(true);
            httpContext.sendRequest("/api/userconfig/", options)
        }
    }

    let xsCol = 6;
    let mdCol = 4;
    return (
        <ConfigSectionsContext.Provider value={{
            sections: configSections,
            edit: editExistingSection, editName: editSectionName, delete: deleteSection,
            addFilter: addFilter, editFilter: editFilter, deleteFilter: deleteFilter
        }}>
            {/* Delete config modal */}
            <Modal show={showDeleteModal} centered={true} onHide={handleDeleteConfigModalClose}>
                <Modal.Title>Confirm Delete</Modal.Title>
                <Modal.Body>
                    <p>
                        Are you sure you want to delete your roundup config for {subreddit}?
                    </p>
                </Modal.Body>
                <Modal.Footer>
                    <Button id={"modal-cancel"} variant={"secondary"}
                            onClick={handleDeleteConfigModalClose}>Cancel</Button>
                    <Button id={"modal-delete"} variant={"danger"}
                            onClick={handleDeleteConfigModalClose}>Delete</Button>
                </Modal.Footer>
            </Modal>
            {/*  Save config with unsaved changes */}
            <Modal show={showUnsavedChangesModal} centered={true} onHide={handleSaveModalClose}>
                <Modal.Title>Unsaved Changes</Modal.Title>
                <Modal.Body>
                    <p>
                        Please save or discard all roundup sections before saving your config
                    </p>
                </Modal.Body>
                <Modal.Footer>
                    <Button id={"modal-cancel"} variant={"primary"} onClick={handleSaveModalClose}>Ok</Button>
                </Modal.Footer>
            </Modal>
            <Container fluid className={"subredditConfig"}>
                <Row className={"subNameAndSaveButton"}>
                    <Col xs={12} md={6}>
                        <Row>
                            <Col xs={4}>
                                <Button variant={"secondary"}
                                        onClick={async event => {
                                            await nav("/")
                                        }}><TbArrowBack/> Back</Button>
                            </Col>
                            <Col xs={8}>
                                <h1>
                                    <Anchor className={"editConfigReddtLink"} href={`https://reddit.com/r/${subreddit}`}>
                                        {subreddit}
                                    </Anchor>
                                </h1>
                            </Col>
                        </Row>
                    </Col>
                    {isSaving ? (
                        <Col xs={4} sm={2}>
                            <Loading/>
                        </Col>
                    ) : (
                        <Col xs={4} sm={2}>
                            <Button variant={"primary"}
                                    onClick={() => saveSubredditConfig(false, true)}>Save</Button>
                        </Col>
                    )}
                    {isSaving ? (
                        <Col xs={4} sm={2}>
                            <Loading/>
                        </Col>
                    ) : (
                        <Col xs={4} sm={2}>
                            <Button variant={"danger"}
                                    onClick={() => setShowDeleteModal(true)}>Delete</Button>
                        </Col>
                    )}
                </Row>
                <Row>
                    {/*<Col xs={xsCol} md={mdCol}>*/}
                    {/*    /!*Radio buttons for selecting delivery medium*!/*/}
                    {/*    <Form.Group>*/}
                    {/*        <Form.Label>Notification Method:</Form.Label>*/}
                    {/*        <br/>*/}
                    {/*        <Form.Check inline*/}
                    {/*                    name={"deliveryMethod"}*/}
                    {/*                    label={"Reddit"}*/}
                    {/*                    id={"deliver-reddit-radio"}*/}
                    {/*                    checked={deliveryMethod && deliveryMethod.toString().toUpperCase() === DELIVER_BY_REDDIT}*/}
                    {/*                    type={"radio"}*/}
                    {/*                    onChange={subredditConfigRadioChange}/>*/}
                    {/*        <Form.Check inline*/}
                    {/*                    type={"radio"}*/}
                    {/*                    name={"deliveryMethod"}*/}
                    {/*                    label={"Email"}*/}
                    {/*                    checked={deliveryMethod && deliveryMethod.toString().toUpperCase() === DELIVER_BY_EMAIL}*/}
                    {/*                    id={"deliver-email-radio"}*/}
                    {/*                    onChange={subredditConfigRadioChange}/>*/}
                    {/*    </Form.Group>*/}
                    {/*</Col>*/}
                    <Col xs={xsCol} md={mdCol}>
                        {/*Daily or weekly mail*/}
                        <Form.Group>
                            <Form.Label>Frequency:</Form.Label>
                            <br/>
                            <Form.Check type={"radio"}
                                        name={"dailyWeeklyRadio"}
                                        inline
                                        label={"Weekly"}
                                        id={"weekly-radio"}
                                        checked={!mailDaily}
                                        onChange={subredditConfigRadioChange}/>
                            <Form.Check type={"radio"}
                                        name={"dailyWeeklyRadio"}
                                        inline
                                        label={"Daily"}
                                        id={"daily-radio"}
                                        checked={mailDaily}
                                        onChange={subredditConfigRadioChange}/>
                        </Form.Group>
                    </Col>
                    {/*Mail day*/}
                        <Col xs={xsCol} md={mdCol}>
                            <Form.Group controlId="selectDay">
                                <Form.Label>When to send:</Form.Label>
                    {!mailDaily &&
                                <Form.Control
                                    className={"max-width-10"}
                                    ref={selectDayRef}
                                    as={"select"}
                                    value={dayToMail}
                                    onChange={(arg) => {
                                        setDayToMail(arg.currentTarget.value);
                                    }}>
                                    <option value={"sunday"}>Sunday</option>
                                    <option value={"monday"}>Monday</option>
                                    <option value={"tuesday"}>Tuesday</option>
                                    <option value={"wednesday"}>Wednesday</option>
                                    <option value={"thursday"}>Thursday</option>
                                    <option value={"friday"}>Friday</option>
                                    <option value={"saturday"}>Saturday</option>
                                </Form.Control>
                    }
                                <br/>
                                <Form.Control as={"select"}
                                                             placeholder={"Select a time"}
                                                             className={"max-width-7"}
                                                             value={mailTime}
                                                             onChange={(arg) => {
                                                                 let val = arg.currentTarget.value;
                                                                 logger("select onchange:", val)
                                                                 setMailTime(val);
                                                             }}>
                                {TIME_VALUES.map((tv, index) => {
                                    return (
                                        <option key={index} value={index}>
                                            {tv}
                                        </option>
                                    )
                                })}
                            </Form.Control>
                            </Form.Group>
                        </Col>
                    {/*<Col xs={xsCol} md={mdCol}>*/}
                    {/*    /!*Mail time*!/*/}
                    {/*    <Form.Group>*/}
                    {/*        <Form.Label>Mail Time (EST):</Form.Label>*/}

                    {/*    </Form.Group>*/}
                    {/*</Col>*/}
                </Row>
                <Row>
                    <Col>
                        <Form.Group>
                            {/* Matchers / Sections */}
                            <Form.Label className={"sectionsLabel"}>Roundup Sections (specify what will be
                                included in the roundup):
                            </Form.Label>
                            <br/>
                            <Button onClick={addDefaultSectionObject}>
                                <FaPlusSquare/> Custom section
                            </Button>
                            {" "}
                            <Button variant={"secondary"} onClick={() => addNewSectionObject(getVideoSection())}>
                                <FaPlusSquare/> Videos
                            </Button>
                            {" "}
                            <Button variant={"secondary"} onClick={() => addNewSectionObject(getImagesSection())}>
                                <FaPlusSquare/> Images
                            </Button>
                            {" "}
                            <Button variant={"secondary"} onClick={() => addNewSectionObject(getStreamingSection())}>
                                <FaPlusSquare/> Music Streaming
                            </Button>
                            <br/>
                            <br/>

                            {configSections.map((section) => {
                                return <ConfigSection saveConfig={saveSubredditConfig} key={section.id}
                                                      id={section.id}/>
                            })}
                        </Form.Group>
                    </Col>
                </Row>
            </Container>
        </ConfigSectionsContext.Provider>
    )
}
import React, {useContext, useRef, useState} from "react";
import Form from "react-bootstrap/Form";
import Button from "react-bootstrap/Button";
// noinspection ES6PreferShortImport
import {FaPlusSquare} from "react-icons/fa/index";
import {
    getDefaultComboFilterObject,
    getDefaultFilterObject,
    SORT_BY_UPVOTES,
    cloneDeep, SORT_BY_COMMENTS, createConfigSectionDisplayName, WARNING_TOAST, SORT_BY_AWARDS
} from "../../util/Util";
import Filter from "./Filter";
import {useSaveInitialValue} from "../../util/SaveInitialValueHook";
import {ConfigSectionsContext} from "../../util/context/ConfigSectionsContext";
import {MyToastContext} from "../../util/context/MyToastContext";
import Modal from "react-bootstrap/Modal";
import {ModalBody, ModalFooter, ModalTitle} from "react-bootstrap";

export default function ConfigSection(props) {
    let toastContext = useContext(MyToastContext);
    let configSectionsContext = useContext(ConfigSectionsContext);
    let thisSection = configSectionsContext.sections.find((cs) => cs.id === props.id);
    let origSection = useSaveInitialValue(thisSection);

    let [sortBy, setSortBy] = useState(thisSection.sortBy);
    let [searchForPosts, setSearchForPosts] = useState(thisSection.searchForPosts);

    let [showDeleteModal, setShowDeleteModal] = useState(false);
    // let scrollValues = useScrollToElement(thisSection.isEditable);
    // let scrollRef = scrollValues.scrollRef;
    let scrollRef = useRef();
    // let scrollToTopOfSection = scrollValues.scrollFunction;

    let [sectionToDelete, setSectionToDelete] = useState(null);

    function saveSection() {
        if (thisSection.displayName.length > 75) {
            toastContext.addToast(`Display name cannot be more than 75 characters. It is currently 
            ${thisSection.displayName.length} characters.`)
        }
        // look for any filters that are still editable
        let editableFilter = thisSection.filterList.find((filter) => {
            return filter.isEditable;
        });

        if (editableFilter) {
            toastContext.addToast("You must save all filters before saving the section", WARNING_TOAST);
        } else {
            thisSection.searchForPosts = searchForPosts;
            thisSection.sortBy = sortBy;
            if (thisSection.isDefaultName || !thisSection.displayName || !thisSection.displayName.trim()) {
                thisSection.displayName = createConfigSectionDisplayName(thisSection);
                thisSection.isDefaultName = true;
            }
            // set the value of origSection, so user can revert back to this value later
            origSection.forceUpdate(thisSection);
            // edit this section in the context
            thisSection.isEditable = false;
            configSectionsContext.edit(thisSection);
            props.saveConfig(true)
        }
    }

    function displayNameChanged(val) {
        // logger("display name changed!!");
        thisSection.isDefaultName = false;
        thisSection.displayName = val.target.value;
        configSectionsContext.editName(thisSection);
    }

    function onRadioButtonChange(arg) {
        if (arg.currentTarget.id.includes("sort-comments")) {
            setSortBy(SORT_BY_COMMENTS);
        } else if (arg.currentTarget.id.includes("sort-awards")) {
            setSortBy(SORT_BY_AWARDS);
        } else if (arg.currentTarget.id.includes("sort-upvotes")) {
            setSortBy(SORT_BY_UPVOTES);
        } else if (arg.currentTarget.id.includes("search-posts")) {
            setSearchForPosts(true);
        } else if (arg.currentTarget.id.includes("search-comments")) {
            if (sortBy === SORT_BY_COMMENTS) {
                setSortBy(SORT_BY_UPVOTES);
            }
            setSearchForPosts(false);
        }
    }

    function addNewFilter(filterObj) {
        configSectionsContext.addFilter(filterObj, thisSection.id, thisSection.id)
    }

    function discardChanges() {
        let origObj = cloneDeep(origSection.current);
        if (!origObj) {
            thisSection.isEditable = false;
            configSectionsContext.edit(thisSection);
            return;
        }
        setSortBy(origObj.sortBy);
        setSearchForPosts(origObj.searchForPosts);

        if (origObj && !origObj.isPremade) {
            origObj.isEditable = false;
            configSectionsContext.edit(origObj);
        } else {
            configSectionsContext.delete(thisSection.id);
        }
        // scrollToTopOfSection();
    }

    // noinspection DuplicatedCode
    function handleDeleteModalClose(resp) {
        if (resp && resp.target.id === "modal-delete") {
            configSectionsContext.delete(sectionToDelete.id);
            // toastContext.addToast("Deleted config section", SUCCESS_TOAST);
        }
        setShowDeleteModal(false);
        setSectionToDelete(null);
    }


    let classes = []
    if (thisSection.isEditable) {
        classes.push("editableSection")
        if (thisSection.maxDepth > 2) {
            // logger("Setting min width 35")
            classes.push("min-width-35")
        }
        if (thisSection.maxDepth > 4) {
            // logger("Setting min width 70")
            classes.push("min-width-70")
        }
    } else {
        classes.push("uneditableSection")
    }
    let sectionClassname = classes.join(" ");
    let sectionId = thisSection.id;
    let deleteMessage = sectionToDelete ? `Are you sure you want to delete this section: ${sectionToDelete.displayName}?`
        : "Are you sure you want to delete this section?"
    let saveAndDelete = <Form.Group className={"invisible-form-group"}>
        {/*<div><b>*/}
        {/*    {thisSection.displayName}*/}
        {/*</b></div>*/}
        <Button variant={"primary"} onClick={saveSection} className={"responsive_button"}>
            Save Section</Button>
        {' '}
        <Button variant={"danger"} onClick={discardChanges} className={"responsive_button"}>
            Discard Changes
        </Button>
    </Form.Group>

    return (
        <div ref={scrollRef} className={sectionClassname + " roundupSectionListItem"} id={sectionId}>

            {/* Delete config section modal */}
            <Modal show={showDeleteModal} centered={true} onHide={handleDeleteModalClose}>
                <ModalTitle>Delete Config Section</ModalTitle>
                <ModalBody>
                    <p>
                        {deleteMessage}
                    </p>
                </ModalBody>
                <ModalFooter>
                    <Button className={"responsive_button"} id={"modal-cancel"} variant={"secondary"}
                            onClick={handleDeleteModalClose}>Cancel</Button>
                    <Button className={"responsive_button"} id={"modal-delete"} variant={"danger"}
                            onClick={handleDeleteModalClose}>Delete</Button>
                </ModalFooter>
            </Modal>

            {thisSection.isEditable
                ?
                <div className={"config_section"}>

                    {/*Display Name*/}
                    <Form.Group controlId={"displayName"}>
                        <Form.Label>Display Name:</Form.Label>
                        <Form.Control
                            placeholder={"Optional..."}
                            type={"text"}
                            className={"max-width-30"}
                            value={thisSection.displayName}
                            onChange={displayNameChanged}/>
                    </Form.Group>


                    {/*Search for posts or comments radio*/}
                    <Form.Group controlId="formSearchFor">
                        <Form.Label>Search For:</Form.Label>
                        <br/>
                        <Form.Check name={thisSection.id + "searchForRadios"}
                            label={"Posts"}
                            id={thisSection.id + "-search-posts"}
                            type={"radio"}
                            checked={searchForPosts}
                            onChange={onRadioButtonChange}
                            className={"search-posts-radio"}/>
                        <Form.Check name={thisSection.id + "searchForRadios"}
                            label={"Comments"}
                            id={thisSection.id + "-search-comments"}
                            type={"radio"}
                            checked={!searchForPosts}
                            onChange={onRadioButtonChange}
                            className={"search-comments-radio"}/>
                    </Form.Group>

                    {/*Sort by upvotes or # comments*/}
                    <Form.Group controlId={"formSortBy"}>
                        <Form.Label>Sort By:</Form.Label>
                        <br/>
                        <Form.Check name={thisSection.id + "sortByRadios"}
                                    checked={sortBy === SORT_BY_UPVOTES}
                                    id={thisSection.id + "-sort-upvotes"}
                                    label={"Upvotes"}
                                    type={"radio"}
                                    className={"sort-upvotes-radio"}
                                    onChange={onRadioButtonChange}/>

                        <Form.Check name={thisSection.id + "sortByRadios"}
                                    checked={sortBy === SORT_BY_AWARDS}
                                    id={thisSection.id + "-sort-awards"}
                                    label={"Awards"}
                                    type={"radio"}
                                    className={"sort-awards-radio"}
                                    onChange={onRadioButtonChange}/>

                        {searchForPosts &&
                            <Form.Check name={thisSection.id + "sortByRadios"}
                                        checked={sortBy === SORT_BY_COMMENTS}
                                        id={thisSection.id + "-sort-comments"}
                                        label={"# of Comments"}
                                        type={"radio"}
                                        className={"sort-comments-radio"}
                                        onChange={onRadioButtonChange}/>
                        }

                    </Form.Group>
                    {/*Post Limit*/}
                    <Form.Group controlId={"postLimit"}>
                        <Form.Label>Max # of {searchForPosts ? "Posts" : "Comments"}:</Form.Label>
                        <Form.Control placeholder={"100"}
                                      className={"max-width-7"}
                                      type={"number"}
                                      value={thisSection.postLimit}
                                      onChange={(val) => {
                                          let v = val.target.value;
                                          if (v) {
                                              v = Math.min(100, Number(v))
                                          }
                                          thisSection.postLimit = v;
                                          configSectionsContext.edit(thisSection);
                                      }}/>
                    </Form.Group>
                    {/*Upvote Threshold*/}
                    <Form.Group controlId={"upvoteThreshold"}>
                        <Form.Label>Upvote Threshold:</Form.Label>
                        <Form.Control placeholder={"0"}
                                      type={"number"}
                                      className={"max-width-7"}
                                      value={thisSection.upvoteThreshold}
                                      onChange={(val) => {
                                          let v = val.target.value;
                                          if (v) {
                                              v = Math.max(0, Number(val.target.value.replace("e", "")));
                                          }
                                          thisSection.upvoteThreshold = v;
                                          configSectionsContext.edit(thisSection);
                                      }}/>
                    </Form.Group>
                    <Form.Group>
                        {/*Filter list (categories)*/}
                        <Form.Label>Keyword Search Filters:</Form.Label>
                        {thisSection.filterList.map((filter) => {
                            return <Filter filterObject={filter} key={filter.id}
                                           parentId={thisSection.id} filterLevel={0}
                                           sectionId={thisSection.id}
                            />
                        })}


                        {thisSection.filterList.length > 0 &&
                            <br/>
                        }
                        <div>
                            <Button variant={"secondary"} className={"responsive_button"}
                                    onClick={() => {
                                        let obj = getDefaultFilterObject();
                                        obj.isEditable = true;
                                        configSectionsContext.addFilter(obj, thisSection.id, thisSection.id)
                                    }}>
                                <FaPlusSquare/> Add filter
                            </Button>
                            {" "}
                            <Button variant={"secondary"} className={"responsive_button"}
                                    onClick={() => {
                                        addNewFilter(getDefaultComboFilterObject());
                                    }}>
                                <FaPlusSquare/> Add combo filter
                            </Button>
                        </div>
                    </Form.Group>

                    {saveAndDelete}
                </div>

                :
                <div className={"config_section"}>
                    <b>
                            {thisSection.displayName}
                    </b>
                    {" "}

                    {/*Edit config section button*/}
                    <Button variant={"secondary"}
                            className={"responsive_button"}
                            style={{marginRight: "15px"}}
                            onClick={() => {
                                // isEditable isn't a local variable, we need to set it on this object, then update the context
                                thisSection.isEditable = true;
                                configSectionsContext.edit(thisSection);
                                // scrollToTopOfSection()
                            }}> Edit </Button>
                    {" "}

                    {/*Delete config section button*/}
                    <Button className={"responsive_button"}
                            variant={"danger"}
                            onClick={() => {
                                setSectionToDelete(thisSection);
                                setShowDeleteModal(true);
                            }}> Delete </Button>
                </div>
            }
        </div>

    )
}
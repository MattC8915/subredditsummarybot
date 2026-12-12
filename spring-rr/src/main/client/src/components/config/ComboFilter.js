import React, {useContext, useState} from "react";
import {
    AND_FILTER, createComboFilter,
    getDefaultComboFilterObject,
    getDefaultFilterObject,
    OR_FILTER, TYPE_COMBO_FILTER, TYPE_SECTION
} from "../../util/Util";
import Filter from "./Filter";
import Button from "react-bootstrap/Button";
import {FaPlusSquare} from "react-icons/fa/index";
import Form from "react-bootstrap/cjs/Form";
import Dropdown from "react-bootstrap/Dropdown";
import {ConfigSectionsContext} from "../../util/context/ConfigSectionsContext";
import Modal from "react-bootstrap/Modal";
import ListGroupItem from "react-bootstrap/ListGroupItem";

export default function ComboFilter(props) {
    let configSectionsContext = useContext(ConfigSectionsContext);
    let filterObject = props.filterObject;
    let [showModal, setShowModal] = useState(false);
    let [deleteAllChildren, setDeleteAllChildren] = useState(false);

    function setfilterType(ctype) {
        filterObject.filterType = ctype;
        configSectionsContext.editFilter(filterObject);
    }

    function comboFilterDropdownSelected(eventKey) {
        if (eventKey === "1") {
            setfilterType(AND_FILTER);
        } else if (eventKey === "2") {
            setfilterType(OR_FILTER);
        }
    }

    function onDeleteDialog() {
        if (filterObject.filterList && filterObject.filterList.length > 0) {
            setShowModal(true);
        } else {
            configSectionsContext.deleteFilter(filterObject.id, props.sectionId);
        }
    }

    function onDeleteModalRadioChange(arg) {
        if (arg.target.id === "moveUp") {
            setDeleteAllChildren(false);
        } else if (arg.target.id === "deleteAll") {
            setDeleteAllChildren(true);
        }
    }

    function getParentType() {
        return props.parentId === props.sectionId ? TYPE_SECTION : TYPE_COMBO_FILTER;
    }

    function onDeleteModalSubmit() {
        if (deleteAllChildren) {
            configSectionsContext.deleteFilter(filterObject.id, props.sectionId);
        } else {
            // get the parent filter/section and add all children to it's filterList
            let filtersToKeep = Array.from(filterObject.filterList);
            configSectionsContext.deleteFilter(filterObject.id, props.sectionId);
            // if the parent is a config section and there are multiple filters to keep - create a new OR wrapper filter
            if (getParentType(props.parentId) === TYPE_SECTION && filtersToKeep && filtersToKeep.length > 1) {
                let newCombo = createComboFilter(filtersToKeep, OR_FILTER);
                configSectionsContext.addFilter(newCombo, props.parentId, props.sectionId);
            } else {
                filtersToKeep.forEach((child) => {
                    configSectionsContext.addFilter(child, props.parentId, props.sectionId);
                });
            }
        }
        setDeleteAllChildren(false);
    }

    let className = filterObject.filterType === AND_FILTER ? "and-filter" : "or-filter";

    let andHeading = "ALL child filters should match the post";
    let orHeading = "ONE or more child filters should match the post";
    let comboFilterButtonText = filterObject.filterType === AND_FILTER ? andHeading : orHeading;
    let dropdownVariant = filterObject.filterType === AND_FILTER ? "warning" : "info";

    let filterLevel = props.filterLevel;
    let nextFilterLevel = filterLevel + 1;
    // hide the delete button if this is a top-level OR filter that has children
    let hideDeleteButton = false;
    // let hideDeleteButton = filterLevel === 0 &&
    //     filterObject.filterType === OR_FILTER &&
    //     filterObject.filterList &&
    //     filterObject.filterList.length > 0
    let deleteModal = <Modal show={showModal} onHide={() => setShowModal(false)}>
        <Modal.Header closeButton>
            <Modal.Title>
                Delete all children?
            </Modal.Title>
        </Modal.Header>
        <Modal.Body>
            Would you like to...
            <Form>
                <Form.Check id={"deleteAll"}
                            checked={deleteAllChildren}
                            type={"radio"}
                            name={"deleteRadios"}
                            onChange={onDeleteModalRadioChange}
                            label={"Delete this filter and delete all children"} inline/>
                <br/>
                <Form.Check id={"moveUp"}
                            checked={!deleteAllChildren}
                            type={"radio"}
                            name={"deleteRadios"}
                            onChange={onDeleteModalRadioChange}
                            label={"Delete this filter and move children up one level"} inline/>
                <br/>
                <Button className={"responsive_button"} type={"submit"} variant={"danger"}
                        onClick={onDeleteModalSubmit}>
                    Delete
                </Button>
            </Form>

        </Modal.Body>
    </Modal>
    return (
        <>

            {deleteModal}

            <div className={className}>
                {/*Dropdown button */}
                <Dropdown title={comboFilterButtonText}
                          onSelect={(eventKey) => comboFilterDropdownSelected(eventKey)}>
                    <Dropdown.Toggle variant={dropdownVariant} className={"responsive_button"}>
                        {comboFilterButtonText}
                    </Dropdown.Toggle>

                    <Dropdown.Menu>
                        <Dropdown.Item eventKey={1}>
                            {andHeading}
                        </Dropdown.Item>
                        <Dropdown.Item eventKey={2}>
                            {orHeading}
                        </Dropdown.Item>
                    </Dropdown.Menu>
                </Dropdown>
                {/*Delete button */}
                {!hideDeleteButton ?
                    <>
                        <Button className={"responsive_button delete_combo_filter"} variant={"danger"} onClick={onDeleteDialog}>
                            Delete
                        </Button>
                    </>
                : null
                }
            </div>

            {/* Children filters */}
            {filterObject.filterList.map((child) => {
                return <Filter filterObject={child} isEditable={false} parentId={filterObject.id}
                               key={child.id} id={child.id} filterLevel={nextFilterLevel}
                               sectionId={props.sectionId}/>
            })}
            <ListGroupItem className={"roundupFilter filter-level-" + nextFilterLevel} style={{padding: "1rem"}}>

            {/*Save / discard buttons*/}
                {" "}
                <Button variant={"secondary"} className={"responsive_button"}
                        onClick={() => {
                            let obj = getDefaultFilterObject();
                            obj.isEditable = true;
                            configSectionsContext.addFilter(obj, filterObject.id, props.sectionId)
                        }}>
                    <FaPlusSquare /> Add filter
                </Button>
                {" "}
                {filterLevel <= 3 &&
                    <Button variant={"secondary"} className={"responsive_button"}
                            onClick={() => {
                                configSectionsContext.addFilter(getDefaultComboFilterObject(), filterObject.id, props.sectionId);
                            }}>
                        <FaPlusSquare /> Add combo filter
                    </Button>
                }
            </ListGroupItem>

            {/*</Container>*/}
        </>
    )
}
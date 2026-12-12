import React, {useContext, useEffect, useState} from "react";
import Form from "react-bootstrap/Form";
import Button from "react-bootstrap/Button";
// noinspection ES6PreferShortImport
import {FaMinusSquare, FaPlusSquare} from "react-icons/fa/index";
import {ConfigSectionsContext} from "../../util/context/ConfigSectionsContext";
import {useSaveInitialValue} from "../../util/SaveInitialValueHook";
import {cloneDeep, ERROR_TOAST} from "../../util/Util";
import {MyToastContext} from "../../util/context/MyToastContext";
import Container from "react-bootstrap/Container";
import Row from "react-bootstrap/Row";
import Col from "react-bootstrap/Col";
import {GaContext} from "../../App";

function findFilterObject(configOrFilterList, filterId) {
    for (let index in configOrFilterList) {
        // noinspection JSUnfilteredForInLoop
        let configOrFilter = configOrFilterList[index];
        if (configOrFilter.id === filterId) {
            // add the action.payload if this id matches action.parentId
            return configOrFilter;
        } else if (configOrFilter.filterList) {
            // if this object has a filterList call this method on all of them
            let foundRecursively = findFilterObject(configOrFilter.filterList, filterId);
            if (foundRecursively) {
                return foundRecursively;
            }
        }
    }
}

export default function KeywordFilter(props) {
    let {logger} = useContext(GaContext)
    let toastContext = useContext(MyToastContext);
    let configSectionsContext = useContext(ConfigSectionsContext);
    let filterObject = findFilterObject(configSectionsContext.sections, props.filterId);
    let origFilterObject = useSaveInitialValue(filterObject);

    function onFilterRadioButtonChange(arg) {
        let new_val = arg.currentTarget.checked;
        switch (arg.currentTarget.id) {
            case "filter-title-radio":
                filterObject.filterTitle = new_val;
                break;
            case "filter-url-radio":
                filterObject.filterUrl = new_val;
                break;
            case "filter-flair-radio":
                filterObject.filterFlair = new_val;
                break;
            case "filter-selftext-radio":
                filterObject.filterSelftext = new_val;
                break;
            default:
                logger("error !! DEFAULT FILTER CASE")
        }
        configSectionsContext.editFilter(filterObject)
    }

    function addKeyphrase() {
        filterObject.keyphraseList.push("");
        configSectionsContext.editFilter(filterObject);
    }

    function editKeyphrase(text, index) {
        // replace the keyphrase at the given index with the new keyphrase
        let kpl = cloneDeep(filterObject.keyphraseList);
        kpl.splice(index, 1, text);
        filterObject.keyphraseList = kpl;
        configSectionsContext.editFilter(filterObject)
    }

    function deleteKeyphrase(index) {
        let kpl = cloneDeep(filterObject.keyphraseList);
        kpl.splice(index, 1);
        filterObject.keyphraseList = kpl;
        configSectionsContext.editFilter(filterObject)
    }

    function saveFilter() {
        // trim whitespace from all phrases
        filterObject.keyphraseList = filterObject.keyphraseList.map((phrase) => {
            phrase = phrase.trim();
            return phrase;
        }).filter((phrase) => {
            return phrase !== "";
        });
        let tooShort = filterObject.keyphraseList.find((kp) => {
            return kp.length < 2;
        })

        // if a phrase is empty, or no checkboxes are checked: alert the user with a toast
        if (tooShort) {
            toastContext.addToast("All phrases must be at least 2 characters long", ERROR_TOAST)
        } else if (filterObject.keyphraseList.length === 0) {
            toastContext.addToast("You need to add at least one phrase to search for.", ERROR_TOAST)
        } else if (!filterObject.filterFlair && !filterObject.filterSelftext && !filterObject.filterTitle
            && !filterObject.filterUrl) {
            toastContext.addToast("You need to choose at least one of the checkboxes to search in the" +
                " title, url, flair, or selftext", ERROR_TOAST);
        } else {
            // if everything looks good save the filter
            filterObject.isEditable = false;
            configSectionsContext.editFilter(filterObject);
            // noinspection JSValidateTypes
            origFilterObject.forceUpdate(filterObject);
        }
    }

    function discardChanges() {
        let origFilter = cloneDeep(origFilterObject.current);
        if (origFilter && !origFilter.isPremade) {
            origFilter.isEditable = false;
            configSectionsContext.editFilter(origFilter);
            props.scrollToTop();
        } else {
            configSectionsContext.deleteFilter(filterObject.id, props.sectionId);
        }
    }

    return (
        <div>
            {filterObject.isEditable ?
                <>
                    {/*This is an editable KEYWORD filter*/}

                    {/*What to filter on*/}
                    <Form.Group>
                        <Form.Label>Search in the:</Form.Label>
                        <br/>
                        <Form.Check label={"Title"}
                                    inline
                                    name={"filterTypeRadios"}
                                    type={"checkbox"}
                                    checked={filterObject.filterTitle}
                                    onChange={onFilterRadioButtonChange}
                                    id={"filter-title-radio"}/>
                        <Form.Check label={"Url"}
                                    inline
                                    name={"filterTypeRadios"}
                                    type={"checkbox"}
                                    checked={filterObject.filterUrl}
                                    onChange={onFilterRadioButtonChange}
                                    id={"filter-url-radio"}/>
                        <Form.Check label={"Flair"}
                                    inline
                                    name={"filterTypeRadios"}
                                    type={"checkbox"}
                                    checked={filterObject.filterFlair}
                                    onChange={onFilterRadioButtonChange}
                                    id={"filter-flair-radio"}/>
                        <Form.Check label={"Selftext"}
                                    inline
                                    name={"filterTypeRadios"}
                                    type={"checkbox"}
                                    checked={filterObject.filterSelftext}
                                    onChange={onFilterRadioButtonChange}
                                    id={"filter-selftext-radio"}/>
                    </Form.Group>

                    {/*List of strings to search for*/}
                    <Form.Group>
                        <Form.Label>For the following phrases:</Form.Label>
                        {filterObject.keyphraseList.map((val, index) => {
                            return <FilterKeyphrase addKeyphrase={addKeyphrase}
                                                    saveKeyphrase={editKeyphrase}
                                                    deleteKeyphrase={deleteKeyphrase}
                                                    key={index}
                                                    index={index}
                                                    keyphrase={val}/>;
                        })}
                        {/*Add phrase button*/}
                        <Button variant={"secondary"} onClick={addKeyphrase} className={"responsive_button"}>
                            <FaPlusSquare/> Add phrase
                        </Button>
                    </Form.Group>

                    {/*Negate checkbox*/}
                    <Form.Group>
                        <Form.Label className={filterObject.isNegated ? "highlight-negate" : ""}>
                            <Form.Check className={"boldText"} type={"checkbox"}
                                        inline
                                        checked={filterObject.isNegated}
                                        onChange={(arg) => {
                                            filterObject.isNegated = arg.currentTarget.checked;
                                            configSectionsContext.editFilter(filterObject);
                                        }}/>
                            Negate this filter
                        </Form.Label>
                    </Form.Group>

                    <Form.Group id={"save-filter-buttons"}>
                        {/*save filter button*/}
                        <Button className={"responsive_button save-filter-button"}
                                variant={"primary"}
                                onClick={saveFilter}>Save Filter</Button>
                        {" "}
                        {/*discard changes button*/}
                        <Button className={"responsive_button save-filter-button"}
                                variant={"danger"}
                                onClick={discardChanges}>
                            Discard Changes
                        </Button>
                    </Form.Group>
                </>
                :
                // Display the following when the Filter is NOT editable
                <>
                    {filterObject.displayName} {" "}

                    {/*Edit button*/}
                    <Button className={"responsive_button"}
                            variant={"secondary"}
                            onClick={() => {
                                filterObject.isEditable = true;
                                configSectionsContext.editFilter(filterObject);
                            }}>
                        Edit
                    </Button>

                    {" "}

                    {/*Delete button*/}
                    <Button className={"responsive_button"}
                            variant={"danger"}
                            onClick={() => configSectionsContext.deleteFilter(filterObject.id, props.sectionId)}>
                        Delete
                    </Button>
                </>
            }
        </div>
    )
}

function FilterKeyphrase(props) {
    let [keyphrase, setKeyphrase] = useState(props.keyphrase);

    useEffect(() => {
        setKeyphrase(props.keyphrase);
    }, [props.keyphrase])

    function saveKeywordOnBlur(val) {
        let keyword = val.currentTarget.value;
        if (!keyword) {
            keyword = "";
        }
        props.saveKeyphrase(keyword, props.index);
    }

    function handleKeyPress(event) {
        if (event.key === "Enter") {
            props.addKeyphrase();
        }
    }

    return (
        <Container>
            <Row>
                <Col xs={12} md={6}>
                    <Form.Control
                        autoFocus={true}
                        value={keyphrase}
                        onKeyPress={handleKeyPress}
                        onBlur={saveKeywordOnBlur}
                        className={"max-width-30"}
                        onChange={(val) => {
                            setKeyphrase(val.currentTarget.value);
                        }}
                    />
                </Col>
                <Col xs={12} md={6}>
                    <Button className={"responsive_button"}
                            variant={"danger"}
                            onClick={() => {
                                props.deleteKeyphrase(props.index);
                            }}>
                        <FaMinusSquare style={{marginBottom: ".2rem"}}/> Delete phrase
                    </Button>
                </Col>

            </Row>
            <br/>
        </Container>
    )
}
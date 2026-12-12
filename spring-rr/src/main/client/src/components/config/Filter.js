import React from "react";
import {KEYWORD_FILTER} from "../../util/Util";
import KeywordFilter from "./KeywordFilter";
import ComboFilter from "./ComboFilter";
import ListGroupItem from "react-bootstrap/ListGroupItem";
import useScrollToElement from "../../util/hooks/useScrollToElement";

export default function Filter(props) {
    let thisFilter = props.filterObject;
    let filterType = thisFilter.filterType || KEYWORD_FILTER;
    let filterLevel = props.filterLevel;

    let scrollValues = useScrollToElement(thisFilter.isEditable);
    let scrollRef = scrollValues.scrollRef;
    let scrollFunction = scrollValues.scrollFunction;

    let isComboFilter = filterType !== KEYWORD_FILTER;

    let className = thisFilter.isEditable
        ? "roundupFilter editableFilter filter-level-" + filterLevel
        : "roundupFilter filter-level-" + filterLevel
    if (isComboFilter) {
        className += " combo-filter"
    }
    return (
        <ListGroupItem ref={scrollRef} className={className}>
            {isComboFilter ?
                <ComboFilter filterObject={thisFilter}
                             parentId={props.parentId} key={props.index} filterLevel={filterLevel}
                             sectionId={props.sectionId}/>
                :
                <KeywordFilter filterId={thisFilter.id}
                               scrollToTop={scrollFunction}
                               parentId={props.parentId} key={props.index} filterLevel={filterLevel}
                               sectionId={props.sectionId}/>
            }
        </ListGroupItem>
    )
}
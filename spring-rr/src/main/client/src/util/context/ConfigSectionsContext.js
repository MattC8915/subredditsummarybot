import {createContext} from "react";
import {
    cloneDeep,
    createComboFilter,
    createConfigSectionDisplayName,
    createFilterDisplayName,
    OR_FILTER, TYPE_SECTION
} from "../Util";


export const ConfigSectionsContext = createContext(null);

export const ADD_FILTER_ACTION = "ADD_FILTER_ACTION";
export const ADD_CONFIG_SECTION_ACTION = "ADD_CONFIG_SECTION_ACTION";

export const EDIT_CONFIG_SECTION_ACTION = "EDIT_CONFIG_SECTION_ACTION";
export const EDIT_CONFIG_NAME_ACTION = "EDIT_CONFIG_NAME_ACTION";
export const EDIT_FILTER_ACTION = "EDIT_FILTER_ACTION";

export const DELETE_FILTER_ACTION = "DELETE_FILTER_ACTION";
export const DELETE_CONFIG_SECTION_ACTION = "DELETE_CONFIG_SECTION_ACTION";

export function configReducer(existingSections, action) {
    let copy = cloneDeep(existingSections);
    let shouldChangeName = true;
    switch (action.type) {
        // Config Sections:
        case ADD_CONFIG_SECTION_ACTION:
            copy.unshift(action.payload);
            break;
        case EDIT_CONFIG_NAME_ACTION:
            shouldChangeName = false;
        // eslint-disable-next-line no-fallthrough
        case EDIT_CONFIG_SECTION_ACTION:
            copy = copy.map((configSection) => {
                if (configSection.id === action.payload.id) {
                    if ((action.payload.isDefaultName || !action.payload.displayName ||
                        !action.payload.displayName.trim()) && shouldChangeName) {

                        action.payload.isDefaultName = true;
                        action.payload.displayName = createConfigSectionDisplayName(action.payload);
                    }
                    return action.payload;
                }
                return configSection;
            });
            break;
        case DELETE_CONFIG_SECTION_ACTION:
            copy = copy.filter((configSection) => {
                return configSection.id !== action.payload;
            });
            break;

        // Filters:
        case ADD_FILTER_ACTION:
            // if parentId is for a section & that section already has 1 filter, add an OR filter that encompasses
            // the children filters
            copy = copy.map((section) => {
                return recursivelyAddFilter(section, action);
            });
            addMaxDepthToSection(copy, action.sectionId)
            break;
        case EDIT_FILTER_ACTION:
            copy = copy.map((configSection) => {
                return recursivelyEditFilter(configSection, action);
            });
            break;
        case DELETE_FILTER_ACTION:
            copy = copy.map((configSection) => {
                return recursivelyDeleteFilter(configSection, action)
            });
            addMaxDepthToSection(copy, action.sectionId)
            break;
        default:
            break;
    }
    return copy;
}

function addMaxDepthToSection(allSections, sectionId) {
    let section = allSections.find((cs) => {
        return cs.id === sectionId;
    });
    section.maxDepth = findDepth(section.filterList);
}

/**
 * Finds the max depth of a list of filters
 * @param filterList
 * @returns {number}
 */
function findDepth(filterList) {
    if (filterList) {
        let depth = filterList.map((f) => {
            return findDepth(f.filterList)
        });
        return 1 + Math.max(0, Math.max(...depth));
    } else {
        return 0
    }
}

function recursivelyDeleteFilter(sectionOrComboFilter, action) {
    if (sectionOrComboFilter.filterList) {
        // filter out the filter to be deleted (if it's there)
        sectionOrComboFilter.filterList = sectionOrComboFilter.filterList.filter((filter) => {
            return filter.id !== action.payload;
        });
        // call this method on all children filters
        sectionOrComboFilter.filterList = sectionOrComboFilter.filterList.map((filter) => {
            return recursivelyDeleteFilter(filter, action);
        });
    }
    return sectionOrComboFilter;
}

/**
 * Recursively look through the config section or combo filter for the section/filter with the id in action.parentId.
 * Once found, push action.payload to the section/filter's filterList
 * @param sectionOrComboFilter
 * @param action
 * @returns {{filterList}|*}
 */
function recursivelyAddFilter(sectionOrComboFilter, action) {
    let newFilterIsCombo = action.payload.filterType !== undefined;
    if (sectionOrComboFilter.id === action.parentId) {
        let newFilterList;
        // if the parent is a section object and there is an existing filter: do some custom logic
        if (sectionOrComboFilter.objectType === TYPE_SECTION && sectionOrComboFilter.filterList.length > 0) {
            if (newFilterIsCombo) {
                // if they're trying to add a combo, add the existing filter as a child to the new combo
                action.payload.filterList.push(...Array.from(sectionOrComboFilter.filterList));
                sectionOrComboFilter.filterList = [action.payload];
            } else {
                // they're adding a keyword filter
                if (sectionOrComboFilter.filterList[0].filterType === OR_FILTER) {
                    // if the existing filter is an OR filter, just add the new filter to that
                    sectionOrComboFilter.filterList[0].filterList.push(action.payload);
                } else {
                    // otherwise create a new OR filter
                    newFilterList = [
                        createComboFilter(sectionOrComboFilter.filterList.concat(action.payload), OR_FILTER)
                    ]
                    sectionOrComboFilter.filterList = newFilterList;
                }
            }
        } else {
            // the parent is a section with no existing filters, or the parent is a combo filter. Just push it
            sectionOrComboFilter.filterList.push(action.payload);
        }
    } else if (sectionOrComboFilter.filterList) {
        // if this object has a filterList call this method on all of them
        sectionOrComboFilter.filterList.map((childFilter) => {
            return recursivelyAddFilter(childFilter, action);
        })
    }
    return sectionOrComboFilter;
}

/**
 * Recursively look through the config section or combo filter for the filter with the id in the action.payload.
 * Once found, replace the old filter with action.payload
 * @param sectionOrComboFilter
 * @param action
 * @returns {{filterList}|*}
 */
function recursivelyEditFilter(sectionOrComboFilter, action) {
    if (sectionOrComboFilter.filterList) {
        sectionOrComboFilter.filterList = sectionOrComboFilter.filterList.map((filter) => {
            // change this child filter to action.payload if the ids match
            if (filter.id === action.payload.id) {
                if (!action.payload.filterType) {
                    action.payload.displayName = createFilterDisplayName(action.payload)
                }
                return action.payload;
            }
            // call this function on the child filter
            recursivelyEditFilter(filter, action);
            return filter;
        })
    }
    return sectionOrComboFilter;
}
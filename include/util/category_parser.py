"""Search query parser

version 2006-03-09

This search query parser uses the excellent Pyparsing module
(http://pyparsing.sourceforge.net/) to parse search queries by users.
It handles:

* 'and', 'or' and implicit 'and' operators;
* parentheses;
* quoted strings;
* wildcards at the end of a search term (help*);

Requirements:
* Python
* Pyparsing

If you run this script, it will perform a number of tests. To use is as a
module, you should use inheritance on the SearchQueryParser class and overwrite
the Get... methods. The ParserTest class gives a very simple example of how this
could work.

-------------------------------------------------------------------------------
Copyright (c) 2006, Estrate, the Netherlands
All rights reserved.

Redistribution and use in source and binary forms, with or without modification,
are permitted provided that the following conditions are met:

* Redistributions of source code must retain the above copyright notice, this
  list of conditions and the following disclaimer.
* Redistributions in binary form must reproduce the above copyright notice,
  this list of conditions and the following disclaimer in the documentation
  and/or other materials provided with the distribution.
* Neither the name of Estrate nor the names of its contributors may be used
  to endorse or promote products derived from this software without specific
  prior written permission.

THIS SOFTWARE IS PROVIDED BY THE COPYRIGHT HOLDERS AND CONTRIBUTORS "AS IS" AND
ANY EXPRESS OR IMPLIED WARRANTIES, INCLUDING, BUT NOT LIMITED TO, THE IMPLIED
WARRANTIES OF MERCHANTABILITY AND FITNESS FOR A PARTICULAR PURPOSE ARE
DISCLAIMED. IN NO EVENT SHALL THE COPYRIGHT OWNER OR CONTRIBUTORS BE LIABLE FOR
ANY DIRECT, INDIRECT, INCIDENTAL, SPECIAL, EXEMPLARY, OR CONSEQUENTIAL DAMAGES
(INCLUDING, BUT NOT LIMITED TO, PROCUREMENT OF SUBSTITUTE GOODS OR SERVICES;
LOSS OF USE, DATA, OR PROFITS; OR BUSINESS INTERRUPTION) HOWEVER CAUSED AND ON
ANY THEORY OF LIABILITY, WHETHER IN CONTRACT, STRICT LIABILITY, OR TORT
(INCLUDING NEGLIGENCE OR OTHERWISE) ARISING IN ANY WAY OUT OF THE USE OF THIS
SOFTWARE, EVEN IF ADVISED OF THE POSSIBILITY OF SUCH DAMAGE.

CONTRIBUTORS:
- Steven Mooij
- Rudolph Froger
- Paul McGuire

- add more docs
- ask someone to check my English texts
- add more kinds of wildcards ('*' at the beginning and '*' inside a word)?
"""
import pyparsing

from model import config_models
from util import Const




def parser():
    """
    This function returns a parser.
    The grammar should be like most full text search engines (Google, Tsearch, Lucene).

    Grammar:
    - a query consists of alphanumeric words
    - words can be used together by using operators ('and' or 'or')
    - words with operators can be grouped with parenthesis
    - a word or group of words can be preceded by a 'not' operator
    - the 'and' operator precedes an 'or' operator
    - if an operator is missing, use an 'and' operator
    """
    operatorOr = pyparsing.Forward()
    modified_alphanums = pyparsing.alphanums + '-_'

    operatorWord = pyparsing.Group(
        pyparsing.Optional(pyparsing.Word(modified_alphanums), None) + pyparsing.Suppress('..') + pyparsing.Optional(
            pyparsing.Word(modified_alphanums), None)).setResultsName(
        'between') | \
                   pyparsing.Group(pyparsing.Word(modified_alphanums) + pyparsing.Suppress('=') + pyparsing.Word(
                       modified_alphanums)).setResultsName('keyword') | \
                   pyparsing.Group(
                       pyparsing.Combine(pyparsing.Word(modified_alphanums) + pyparsing.Suppress('*'))).setResultsName(
                       'wordwildcard') | \
                   pyparsing.Group(pyparsing.Word(modified_alphanums)).setResultsName('word')

    operatorQuotesContent = pyparsing.Forward()
    operatorQuotesContent << (
            (operatorWord + operatorQuotesContent) | operatorWord
    )

    operatorSingleQuotes = pyparsing.Group(
        pyparsing.Suppress('\'') + operatorQuotesContent + pyparsing.Suppress('\'')
    ).setResultsName("quotes") | operatorWord

    operatorParenthesis = pyparsing.Group(
        (pyparsing.Suppress("(") + operatorOr + pyparsing.Suppress(")"))
    ).setResultsName("parenthesis") | operatorSingleQuotes

    operatorNot = pyparsing.Forward()
    operatorNot << (pyparsing.Group(
        pyparsing.Suppress(pyparsing.Keyword("not", caseless=True)) + operatorNot
    ).setResultsName("not") | operatorParenthesis)

    operatorAnd = pyparsing.Forward()
    operatorAnd << (pyparsing.Group(
        operatorNot + pyparsing.Suppress(pyparsing.Keyword("and", caseless=True)) + operatorAnd
    ).setResultsName("and") | pyparsing.Group(
        operatorNot + pyparsing.OneOrMore(~pyparsing.oneOf("and or") + operatorAnd)
    ).setResultsName("and") | operatorNot)

    operatorOr << (pyparsing.Group(
        operatorAnd + pyparsing.Suppress(pyparsing.Keyword("or", caseless=True)) + operatorOr
    ).setResultsName("or") | operatorAnd)

    return operatorOr.parseString


class SearchQueryParser:

    def __init__(self):
        self._methods = {
            'and': self.evaluateAnd,
            'or': self.evaluateOr,
            'not': self.evaluateNot,
            'parenthesis': self.evaluateParenthesis,
            'word': self.evaluateWord,
            'quotes': self.evaluateQuotes
        }
        self._parser = parser()

    def evaluateAnd(self, argument):
        """
        concatenate the two includes lists

        a_rappers: [{title: 'chance','vic'} {link: 'youtube'}]
        b_rappers: [title: 'migos','kanye']

        a_rappers AND b_rappers: [
          {title: 'chance', 'vic'},
          {title: 'migos', 'kanye'},
          {link: 'youtube'}
        ]
        :param argument:
        :return:
        """
        first = self.evaluate(argument[0])
        second = self.evaluate(argument[1])
        return config_models.KeywordAnd(first, second)

    def evaluateOr(self, argument):
        """
        Create an object to represent 'x OR y'
        :param argument: two lists of KeywordIncludes to 'OR' together
        :return: the final list of KeywordIncludes representing first || second
        """
        first = self.evaluate(argument[0])
        second = self.evaluate(argument[1])
        if first == second:
            return first
        return config_models.KeywordOr(first, second)

    def evaluateQuotes(self, argument):
        return self.GetQuotes(argument[0])

    def evaluateNot(self, argument):
        return self.GetNot(self.evaluate(argument[0]))

    def evaluateParenthesis(self, argument):
        return self.evaluate(argument[0])

    def evaluateWord(self, argument):
        return self.GetWord(argument[0])

    def evaluate(self, argument):
        return self._methods[argument.getName()](argument)

    def Parse(self, query):
        return self.evaluate(self._parser(query)[0])

    def GetWord(self, word):
        return []

    def GetQuotes(self, word):
        return []

    def GetNot(self, not_set):
        return []


class CategoryParser(SearchQueryParser):
    """
    Parses a category combination
    """

    single_categories = {
    }

    def __init__(self, single_categories):
        SearchQueryParser.__init__(self)
        for cat in single_categories:
            self.single_categories[cat.name] = cat.keyword_matcher

    def GetWord(self, word):
        if word in self.single_categories:
            return self.single_categories[word]

        plus_prefix = word[0] == "+" and word[1:] in self.single_categories
        prefix_with_space = word[0] == "+" and word[1] == " " and word[2:] in self.single_categories

        if plus_prefix or prefix_with_space:
            pass
        else:
            return None

    def GetQuotes(self, word):
        matcher = config_models.KeywordIs(Const.KeywordType.TITLE, [word[0]], None)
        return matcher

    def GetNot(self, includes_obj):
        return config_models.KeywordNot(includes_obj)

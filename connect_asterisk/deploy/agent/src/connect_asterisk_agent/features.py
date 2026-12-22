"""Generate and check a bounded set of Asterisk phone features."""
import re
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator


Code = Annotated[str, Field(pattern=r'^[*#][0-9*#]{1,6}$')]


class Features(BaseModel):
    model_config = ConfigDict(extra='forbid', strict=True, hide_input_in_errors=True)

    pickup: Code = '*8'
    blind: Code = '##'
    attended: Code = '*7'
    abort: Code = '**'
    park: Annotated[int, Field(ge=1, le=99999999)] = 7000
    slots: Annotated[int, Field(ge=1, le=100)] = 20
    seconds: Annotated[int, Field(ge=5, le=3600)] = 60

    @model_validator(mode='after')
    def check_codes(self):
        ordered = sorted((self.pickup, self.blind, self.attended, self.abort, '*43'))
        if any(b.startswith(a) for a, b in zip(ordered, ordered[1:])):
            raise ValueError('Overlapping feature codes')
        return self

    @property
    def numbers(self):
        return range(self.park, self.park + self.slots + 1)

    def write(self, directory, *, missing_only=False):
        for name, lines in {
            'features.conf': ['[general]', f'pickupexten={self.pickup}', f'atxferabort={self.abort}',
                              '[featuremap]', f'atxfer={self.attended}', f'blindxfer={self.blind}'],
            'res_parking.conf': ['[default]', f'parkext => {self.park}',
                                 f'parkpos => {self.park + 1}-{self.park + self.slots}',
                                 'context => parkedcalls', f'parkingtime => {self.seconds}'],
        }.items():
            path = directory / name
            if not missing_only or not path.exists():
                temp = directory / (name + '.new')
                temp.write_text('\n'.join(lines) + '\n')
                temp.replace(path)

    def matches(self, features, parking):
        for label, value in (('Pickup', self.pickup), ('Blind Transfer', self.blind),
                             ('Attended Transfer', self.attended)):
            if not any(row.startswith(label + ' ') and row.split()[-1] == value
                       for row in features.splitlines()):
                return False
        return all(re.search(rf'^{label}\s*:\s*{value}\s*$', parking, re.M)
                   for label, value in (('Parking Extension', self.park),
                                        ('Parking Spaces', f'{self.park + 1}-{self.park + self.slots}'),
                                        ('Parking Time', f'{self.seconds} sec')))
